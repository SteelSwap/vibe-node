{-# LANGUAGE ScopedTypeVariables #-}

-- | GHC reference for vibe.core.resource_registry's handling of a throwTo that
-- arrives while a bracket's release cleans up after a synchronous exception
-- (m7.8.16c, VNODE-660).
--
-- Each scenario runs one thread T1 with a body that uses generalBracket, and a
-- thrower that throws AsyncCancelled to T1 at a point T1 chooses. The program
-- prints a JSON array with one object per scenario: what the catcher of the
-- bracket saw, the events T1 logged in order, what ended T1's body, whether
-- the throw was delivered (and where), and whether the thrower's throwTo
-- returned. Only T1 logs, so the output is deterministic; the interleavings
-- are fixed with MVars and with GHC.Conc.threadStatus (the release waits
-- until the thrower is blocked in throwTo, which is when the throw is
-- pending), not with delays.
--
-- Semantics exercised (GHC base Control.Exception): catch runs its handler
-- with asynchronous exceptions masked; a throwTo to a masked thread is
-- delivered when the thread unmasks or blocks in an interruptible operation,
-- and never if the thread finishes masked (throwTo then returns);
-- uninterruptibleMask holds a throwTo across blocking operations too.
--
-- generalBracket is the io-classes / exceptions definition for IO, written
-- out here so that the program needs only base. T1 is forked as io-classes'
-- async does (mask, then try (restore body)), so T1 ends masked.
--
-- Captured by capture_masked_handler_order.sh next to this file; the vibe
-- side is packages/vibe-core/tests/test_inflight_exception.py.
module Main (main) where

import Control.Concurrent
  ( MVar
  , ThreadId
  , forkIO
  , killThread
  , newEmptyMVar
  , newMVar
  , putMVar
  , readMVar
  , takeMVar
  , withMVar
  , yield
  )
import Control.Exception
  ( Exception (..)
  , SomeException
  , asyncExceptionFromException
  , asyncExceptionToException
  , catch
  , evaluate
  , mask
  , mask_
  , throwIO
  , throwTo
  , try
  , uninterruptibleMask_
  )
import Data.IORef (IORef, atomicModifyIORef', newIORef, readIORef)
import Data.List (intercalate, isPrefixOf, isSuffixOf)
import GHC.Conc (BlockReason (..), ThreadStatus (..), threadStatus)

-- | The synchronous exceptions: E (what use raises), R (what a release
-- raises), F (what a handler raises).
newtype Sync = Sync String
  deriving (Show)

instance Exception Sync

-- | io-classes' AsyncCancelled: an asynchronous exception.
data AsyncCancelled = AsyncCancelled
  deriving (Show)

instance Exception AsyncCancelled where
  toException = asyncExceptionToException
  fromException = asyncExceptionFromException

data ExitCase a = ExitCaseSuccess a | ExitCaseException SomeException

-- | io-classes Control.Monad.Class.MonadThrow generalBracket, IO instance.
generalBracket :: IO r -> (r -> ExitCase b -> IO c) -> (r -> IO b) -> IO (b, c)
generalBracket acquire release use = mask $ \unmasked -> do
  resource <- acquire
  b <-
    unmasked (use resource) `catch` \(e :: SomeException) -> do
      _ <- release resource (ExitCaseException e)
      throwIO e
  c <- release resource (ExitCaseSuccess b)
  return (b, c)

name :: SomeException -> String
name e
  | Just (Sync s) <- fromException e = s
  | Just AsyncCancelled <- fromException e = "T"
  | otherwise = "other:" ++ show e

data Env = Env
  { logE :: String -> IO ()
  , throwPending :: IO ()
  -- ^ Ask the thrower to throw, then wait (without blocking interruptibly)
  -- until its throwTo is pending: the thrower is blocked in it.
  , throwWhileBlocked :: IO ()
  -- ^ Block under uninterruptibleMask_ while the thrower throws; released once
  -- the throw is pending.
  , throwWhileInterruptible :: IO ()
  -- ^ Block interruptibly (a takeMVar under the release's mask) while the
  -- thrower throws: the throw is delivered there.
  }

awaitBlockedOnException :: ThreadId -> IO ()
awaitBlockedOnException tid = do
  st <- threadStatus tid
  case st of
    ThreadBlocked BlockedOnException -> return ()
    ThreadFinished -> return ()
    _ -> yield >> awaitBlockedOnException tid

-- | Catch with a logged handler, as the scenarios' catcher of the bracket.
catcher :: Env -> String -> IO () -> IO ()
catcher env tag action =
  action `catch` \(e :: SomeException) -> do
    logE env (tag ++ "_saw:" ++ name e)
    logE env (tag ++ "_end")

-- | The catcher, with work done inside its (masked) handler before it ends:
-- the throw pending since the release must wait for the whole handler.
catcherDoing :: Env -> String -> IO () -> IO () -> IO ()
catcherDoing env tag inHandler action =
  action `catch` \(e :: SomeException) -> do
    logE env (tag ++ "_saw:" ++ name e)
    inHandler
    logE env (tag ++ "_body_done")
    logE env (tag ++ "_end")

-- | s1 with `inHandler` run inside the catcher's handler.
withHandlerBody :: IO () -> Env -> IO ()
withHandlerBody inHandler env = do
  catcherDoing env "handler" inHandler (bracketE env "" (throwPending env))
  logE env "after_handler"

-- | Plain work inside the handler, for about as long as the vibe side's spin
-- (a pure computation: no interruptible operation, so nothing is delivered).
spinInside :: IO ()
spinInside = () <$ evaluate (sum [1 .. 20000000 :: Int])

-- | The bracket of most scenarios: use raises E; the release runs `inRelease`.
bracketE :: Env -> String -> IO () -> IO ()
bracketE env tag inRelease =
  () <$ generalBracket
    (return ())
    ( \_ _ -> do
        logE env (tag ++ "release_start")
        inRelease
        logE env (tag ++ "release_end")
    )
    (\_ -> throwIO (Sync "E"))

scenarios :: [(String, Env -> IO ())]
scenarios =
  [ ( "s1_throw_during_release_after_e"
    , \env -> do
        catcher env "handler" (bracketE env "" (throwPending env))
        logE env "after_handler"
    )
  , ( "s2_thread_ends_masked"
    , \env -> bracketE env "" (throwPending env)
    )
  , ( "s3_release_raises_r"
    , \env -> do
        catcher env "handler" (bracketE env "" (throwPending env >> throwIO (Sync "R")))
        logE env "after_handler"
    )
  , ( "s4_release_after_success"
    , \env -> do
        catcher env "handler" $
          () <$ generalBracket
            (return ())
            ( \_ _ -> do
                logE env "release_start"
                throwPending env
                logE env "release_end"
            )
            (\_ -> logE env "use_returned")
        logE env "after_handler"
    )
  , ( "s5_uninterruptible_wait_in_release"
    , \env -> do
        catcher env "handler" (bracketE env "" (throwWhileBlocked env))
        logE env "after_handler"
    )
  , ( "s6_interruptible_wait_in_release"
    , \env -> do
        catcher env "handler" (bracketE env "" (throwWhileInterruptible env))
        logE env "after_handler"
    )
  , ( "s7_nested_brackets"
    , \env -> do
        catcher env "handler" $
          () <$ generalBracket
            (return ())
            ( \_ _ -> do
                logE env "outer_release_start"
                logE env "outer_release_end"
            )
            (\_ -> bracketE env "inner_" (throwPending env))
        logE env "after_handler"
    )
  , ( "s8_handler_raises_f"
    , \env -> do
        catcher env "handler2" $
          bracketE env "" (throwPending env)
            `catch` \(e :: SomeException) -> do
              logE env ("handler_saw:" ++ name e)
              throwIO (Sync "F")
        logE env "after_handler"
    )
  , ( "s9_handler_masks_inside"
    , withHandlerBody (mask_ (return ()))
    )
  , ( "s10_handler_takes_a_free_lock"
    , \env -> do
        lock <- newMVar ()
        -- withMVar on a full MVar: the takeMVar does not block, so it is not
        -- an interruptible point (vibe: a free MaskedLock).
        withHandlerBody (withMVar lock (\_ -> return ())) env
    )
  , ( "s11_handler_runs_long"
    , withHandlerBody spinInside
    )
  ]

-- | Where the throw was delivered, from what T1 saw (the same rule as the
-- vibe test): "never", "in_release" (a release did not finish and T was
-- caught), "at_bracket_exit" (a handler saw T after the release finished),
-- or "after_handler" (T ended the body after every handler saw something else).
delivered :: [String] -> String -> String
delivered events outcome
  | not sawT && outcome /= "T" = "never"
  | sawT && not (any ("release_end" `isSuffixOf`) events) = "in_release"
  | sawT = "at_bracket_exit"
  | otherwise = "after_handler"
  where
    sawT = any (":T" `isSuffixOf`) events

caughtBy :: [String] -> Maybe String
caughtBy events =
  case [drop (length "handler_saw:") e | e <- events, "handler_saw:" `isPrefixOf` e] of
    (x : _) -> Just x
    [] -> Nothing

runScenario :: (String, Env -> IO ()) -> IO String
runScenario (sid, body) = do
  ref <- newIORef [] :: IO (IORef [String])
  goThrow <- newEmptyMVar :: IO (MVar ())
  proceed <- newEmptyMVar :: IO (MVar ())
  wantRelease <- newEmptyMVar :: IO (MVar ())
  t1Var <- newEmptyMVar :: IO (MVar ThreadId)
  t1Done <- newEmptyMVar :: IO (MVar String)
  throwerDone <- newEmptyMVar :: IO (MVar ())
  let logIt s = atomicModifyIORef' ref (\xs -> (s : xs, ()))
  thrower <- forkIO $ do
    t1 <- readMVar t1Var
    takeMVar goThrow
    throwTo t1 AsyncCancelled
    putMVar throwerDone ()
  releaser <- forkIO $ do
    takeMVar wantRelease
    awaitBlockedOnException thrower
    putMVar proceed ()
  let env =
        Env
          { logE = logIt
          , throwPending = do
              putMVar goThrow ()
              awaitBlockedOnException thrower
          , throwWhileBlocked = uninterruptibleMask_ $ do
              putMVar goThrow ()
              putMVar wantRelease ()
              takeMVar proceed
              logIt "uninterruptible_wait_end"
          , throwWhileInterruptible = do
              putMVar goThrow ()
              takeMVar proceed
          }
  t1 <- mask $ \restore -> forkIO $ do
    r <- try (restore (body env))
    putMVar t1Done (either name (const "returned") (r :: Either SomeException ()))
  putMVar t1Var t1
  outcome <- takeMVar t1Done
  takeMVar throwerDone -- the throwTo returned (delivered, or T1 finished masked)
  killThread releaser
  events <- reverse <$> readIORef ref
  return $
    "{"
      ++ intercalate
        ", "
        [ field "id" (jstr sid)
        , field "caught" (maybe "null" jstr (caughtBy events))
        , field "events" ("[" ++ intercalate ", " (map jstr events) ++ "]")
        , field "outcome" (jstr outcome)
        , field "delivered" (jstr (delivered events outcome))
        , field "throw_returned" "true"
        ]
      ++ "}"
  where
    field k v = jstr k ++ ": " ++ v

jstr :: String -> String
jstr s = "\"" ++ concatMap esc s ++ "\""
  where
    esc '"' = "\\\""
    esc '\\' = "\\\\"
    esc c = [c]

main :: IO ()
main = do
  objs <- mapM runScenario scenarios
  putStrLn ("[\n" ++ intercalate ",\n" objs ++ "\n]")
