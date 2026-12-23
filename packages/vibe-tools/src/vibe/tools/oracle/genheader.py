"""Client for Haskell's ``gen-header`` (m7.0.10c), shipped in the ledger-oracle image.

``gen-header`` is ouroboros-consensus 5.5.0.0's own ``executable gen-header``
(``ouroboros-consensus.cabal:2216-2232``), compiled unchanged by
``infra/ledger-oracle/Dockerfile`` (stages ``gen-header-deps`` and
``gen-header-build``) against the cardano-node 11.2.4 build plan and copied
into the runtime image next to ``ledger-oracle``. It has two commands
(``ouroboros-consensus-cardano/app/GenHeader/Parsers.hs:38-74``; paths under
``vendor/ouroboros-consensus`` at 88ae3dbc):

* ``generate --count N``: ``generateSamples n = generate (resize n
  genSample)`` (``unstable-protocol-testlib/.../Praos/Header.hs:127-128``),
  printed as one JSON array (``Cardano/Tools/Headers.hs:67-69``). One
  ``genContext`` (Header.hs:408-420) and ``N`` ``genMutatedHeader`` pairs
  (Header.hs:150-154). QuickCheck's ``generate`` draws a fresh seed: Haskell
  exposes **no seed option and no mutation option**; the mutation of each
  header is drawn by ``genMutation`` (Header.hs:262-279) with weights 4 for
  ``NoMutation`` and 1 for each other constructor (``MutateCounterOver1``
  only when the certificate counter exceeds 10).
* ``validate``: reads such an array on stdin and prints one line per element,
  ``show`` of ``ValidationResult`` (Headers.hs:70-77): ``Valid m`` when the
  header validates and ``m`` is ``NoMutation``, or when validation fails with
  the error ``expectedError m`` (Header.hs:240-260) expects; else
  ``Invalid m "message"``. Validation is Praos's ``doValidateKESSignature``
  then ``doValidateVRFSignature`` (Headers.hs:80-112;
  ``ouroboros-consensus-protocol/.../Protocol/Praos.hs:576-668``) against a
  pool distribution in which the context's cold key owns all the stake.

Next to it the image carries ``gen-header-seeded``, **ours**
(``infra/ledger-oracle/gen-header/seeded/Main.hs``): ``--seed S --count N``
prints what ``generate --count N`` would print had QuickCheck's ``generate``
drawn the seed ``mkQCGen S``. It runs Haskell's own generator, ``unGen
(resize N genSample) (mkQCGen S) 30`` (QuickCheck 2.18.0.0
``Test/QuickCheck/Gen.hs:66-69``, ``:236-239``; ``Test/QuickCheck/Random.hs:86-91``),
and prints it as ``run`` does, so the same seed and count give the same bytes
and Haskell's unchanged ``validate`` judges them. It generates nothing itself.

The image is the ledger oracle's, pinned by ID (:data:`ledger.PINNED_IMAGES`):
the client runs the ID :func:`ledger.require_pinned` checked, never the tag;
``VIBE_LEDGER_ORACLE_ALLOW_UNPINNED=1`` lets a dev build answer, and
:func:`ledger.require_freezable` keeps such answers out of frozen vectors.
Every parser here fails closed: an unknown JSON field, a missing one, an
unknown ``Mutation`` constructor, a malformed hex string, a line of
``validate`` output that is neither form, or a verdict for a different
mutation than the one sent raises :class:`GenHeaderError`.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Final, Literal

from vibe.tools.oracle import ledger
from vibe.tools.oracle.ledger import DEFAULT_IMAGE, LedgerOracleError

__all__ = [
    "CONSENSUS_COMMIT",
    "CONTEXT_FIELDS",
    "DEFAULT_IMAGE",
    "EXPECTED_ERROR",
    "EXPECTED_VERSIONS",
    "HASKELL_SOURCES",
    "MUTATIONS",
    "MUTATION_WEIGHTS",
    "VERSIONS_PATH",
    "GenHeader",
    "GenHeaderError",
    "GeneratorContext",
    "JsonNumber",
    "Mutation",
    "Runner",
    "SEEDED_ENTRYPOINT",
    "SEED_MAX",
    "Sample",
    "ValidationResult",
    "decode_haskell_string",
    "dumps",
    "encode_samples",
    "loads",
    "parse_context",
    "parse_samples",
    "parse_validation",
    "parse_versions",
]

#: ouroboros-consensus commit of the 5.5.0.0 release (vendor/pins.toml).
CONSENSUS_COMMIT: Final = "88ae3dbc203891130b77247d9efd0f5606da1533"

#: The Haskell sources whose code answers, with their SHA-256 at
#: :data:`CONSENSUS_COMMIT`. The Dockerfile checks the same hashes against
#: the 5.5.0.0 tarball it compiles from; the client test checks them
#: against ``vendor/ouroboros-consensus``.
HASKELL_SOURCES: Final[Mapping[str, str]] = {
    "ouroboros-consensus-cardano/app/gen-header.hs": (
        "b3c99ee113a65291396d859d7d6c9741b512245cbbdb8123f43f737a7fe5939c"
    ),
    "ouroboros-consensus-cardano/app/GenHeader/Parsers.hs": (
        "8445e3368e1f377e0922f9b19fa9cfa5ab69588822a72908b601dc887e19f4ee"
    ),
    "ouroboros-consensus-cardano/src/unstable-cardano-tools/Cardano/Tools/Headers.hs": (
        "21187f3b0dc09ed7b68a23ad1ddaaef168859093667a81acb43e57d0c1caf93a"
    ),
    (
        "ouroboros-consensus-protocol/src/unstable-protocol-testlib/"
        "Test/Ouroboros/Consensus/Protocol/Praos/Header.hs"
    ): "2fbc765f87da316cb5d5a8508da13307a2fca66208995fc11bb39c04ebcef3aa",
    (
        "ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/"
        "Ouroboros/Consensus/Protocol/Praos.hs"
    ): "762e9bf1525402c759ad57f498dda8347b89d88ff5e7c14a9989042c0b908e6f",
}

Mutation = Literal[
    "NoMutation",
    "MutateKESKey",
    "MutateColdKey",
    "MutateKESPeriod",
    "MutateKESPeriodBefore",
    "MutateCounterOver1",
    "MutateCounterUnder",
]

#: ``data Mutation`` in constructor order (Header.hs:217-233). Its JSON is
#: the constructor name (generic ``ToJSON`` of an all-nullary sum,
#: Header.hs:235-238).
MUTATIONS: Final[tuple[Mutation, ...]] = (
    "NoMutation",
    "MutateKESKey",
    "MutateColdKey",
    "MutateKESPeriod",
    "MutateKESPeriodBefore",
    "MutateCounterOver1",
    "MutateCounterUnder",
)

#: ``expectedError`` (Header.hs:240-260): the ``PraosValidationErr``
#: constructor (Praos.hs:345-383) each mutation must produce. ``Valid m``
#: from ``validate`` means validation failed with exactly this constructor.
#: Haskell's names cross over: ``MutateKESPeriod`` moves the certificate's
#: start period past the current one (KESBeforeStartOCERT), and
#: ``MutateKESPeriodBefore`` moves the slot past the key's last period
#: (KESAfterEndOCERT).
EXPECTED_ERROR: Final[Mapping[Mutation, str | None]] = {
    "NoMutation": None,
    "MutateKESKey": "InvalidKesSignatureOCERT",
    "MutateColdKey": "InvalidSignatureOCERT",
    "MutateKESPeriod": "KESBeforeStartOCERT",
    "MutateKESPeriodBefore": "KESAfterEndOCERT",
    "MutateCounterOver1": "CounterOverIncrementedOCERT",
    "MutateCounterUnder": "CounterTooSmallOCERT",
}

#: ``genMutation``'s frequencies (Header.hs:262-279); ``MutateCounterOver1``
#: is drawn only when the certificate counter is above 10.
MUTATION_WEIGHTS: Final[Mapping[Mutation, int]] = {
    "NoMutation": 4,
    "MutateKESKey": 1,
    "MutateColdKey": 1,
    "MutateKESPeriod": 1,
    "MutateKESPeriodBefore": 1,
    "MutateCounterOver1": 1,
    "MutateCounterUnder": 1,
}

#: The keys of ``ToJSON GeneratorContext`` (Header.hs:340-364), in source
#: order; aeson prints an object's keys sorted.
CONTEXT_FIELDS: Final[tuple[str, ...]] = (
    "praosSlotsPerKESPeriod",
    "praosMaxKESEvo",
    "kesSignKey",
    "coldSignKey",
    "vrfSignKey",
    "vrfVKeyHash",
    "nonce",
    "ocertCounters",
    "activeSlotCoeff",
)

#: Raw key sizes in the context (``rawEncodeFixedSized``, Header.hs:354-361):
#: the unsound pure Sum6KES Ed25519/Blake2b-256 signing key, the Ed25519 seed,
#: the Praos VRF key in its batch-compatible (64-byte) form, a Blake2b-256
#: hash and a 32-byte nonce.
_SIZES: Final[Mapping[str, int]] = {
    "kesSignKey": 608,
    "coldSignKey": 32,
    "vrfSignKey": 64,
    "vrfVKeyHash": 32,
    "nonce": 32,
}
_KEY_HASH_SIZE: Final = 28
_WORD64: Final = 2**64

#: Our seeded exporter of Haskell's generator (infra/ledger-oracle/gen-header/seeded/Main.hs).
SEEDED_ENTRYPOINT: Final = "gen-header-seeded"
#: Largest ``--seed``: ``mkQCGen :: Int -> QCGen`` (QuickCheck 2.18.0.0
#: ``Test/QuickCheck/Random.hs:86``) takes a 64-bit GHC ``Int``; seeds are
#: kept non-negative.
SEED_MAX: Final = 2**63 - 1

#: Where the Dockerfile writes the versions the gen-header plan resolved.
VERSIONS_PATH: Final = "/usr/local/share/gen-header/versions.json"

#: Versions gen-header must link (cardano-node 11.2.4 release notes,
#: infra/ledger-oracle/cabal.project and cabal.project.freeze).
EXPECTED_VERSIONS: Final[Mapping[str, str]] = {
    "QuickCheck": "2.18.0.0",
    "cardano-crypto-class": "2.6.0.1",
    "cardano-crypto-praos": "2.2.4.0",
    "cardano-ledger-binary": "1.10.1.0",
    "cardano-ledger-core": "1.23.0.0",
    "cardano-protocol": "0.2.0.3",
    "cardano-protocol-tpraos": "1.6.0.1",
    "optparse-applicative": "0.19.0.0",
    "ouroboros-consensus": "5.5.0.0",
    "with-utf8": "1.1.0.0",
}
_EXPECTED_COMPILER: Final = "ghc-9.6.7"


class GenHeaderError(LedgerOracleError):
    """gen-header failed, or printed something the client does not recognise."""


# --------------------------------------------------------------------------
# Values
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GeneratorContext:
    """``GeneratorContext`` (Header.hs:318-327) as its ``ToJSON`` prints it.

    ``ocert_counters`` maps a block-issuer key hash to the last certificate
    counter seen; ``active_slot_coeff`` is ``activeSlotVal`` (a rational in
    (0, 1]). ``vrf_vkey_hash`` is printed by Haskell but not read back
    (Header.hs:366-380); the client checks nothing about it beyond its size.
    """

    praos_slots_per_kes_period: int
    praos_max_kes_evo: int
    kes_sign_key: bytes
    cold_sign_key: bytes
    vrf_sign_key: bytes
    vrf_vkey_hash: bytes
    nonce: bytes
    ocert_counters: tuple[tuple[bytes, int], ...]
    active_slot_coeff: Fraction

    def to_json(self) -> dict[str, Any]:
        """The JSON object Haskell's ``FromJSON GeneratorContext`` reads back.

        Keys in aeson's order (sorted), as ``generate`` prints them.
        """
        obj = {
            "praosSlotsPerKESPeriod": self.praos_slots_per_kes_period,
            "praosMaxKESEvo": self.praos_max_kes_evo,
            "kesSignKey": self.kes_sign_key.hex(),
            "coldSignKey": self.cold_sign_key.hex(),
            "vrfSignKey": self.vrf_sign_key.hex(),
            "vrfVKeyHash": self.vrf_vkey_hash.hex(),
            "nonce": self.nonce.hex(),
            "ocertCounters": {k.hex(): v for k, v in self.ocert_counters},
            "activeSlotCoeff": JsonNumber(_aeson_scientific(self.active_slot_coeff)),
        }
        return dict(sorted(obj.items()))


@dataclass(frozen=True, slots=True)
class Sample:
    """One ``(GeneratorContext, MutatedHeader)`` pair (Header.hs:134, :281-307).

    ``header`` is the Praos ``Header`` CBOR, ``serialize'`` at
    ``natVersion @MaxVersion`` (Header.hs:131-132, :294).
    """

    context: GeneratorContext
    header: bytes
    mutation: Mutation


@dataclass(frozen=True, slots=True)
class ValidationResult:
    """One line of ``validate``: ``show`` of ``ValidationResult`` (Headers.hs:77).

    ``valid`` is Haskell's ``Valid``: the header was accepted (``NoMutation``)
    or rejected with :attr:`expected_error`. ``message`` is the ``Invalid``
    case's text (``show`` of the unexpected error, or Haskell's "Expected error
    from mutation ..." when validation succeeded).
    """

    valid: bool
    mutation: Mutation
    message: str | None

    @property
    def expected_error(self) -> str | None:
        """The ``PraosValidationErr`` constructor ``expectedError`` requires."""
        return EXPECTED_ERROR[self.mutation]


# --------------------------------------------------------------------------
# JSON (fail closed)
# --------------------------------------------------------------------------


def _aeson_scientific(value: Fraction) -> str:
    """The text aeson writes for ``toJSON`` of a positive terminating decimal.

    ``toJSON (BoundedRatio b Word64)`` is the ``Scientific`` of
    ``fromRationalRepetendLimited`` (cardano-ledger-core BaseTypes.hs:430-436).
    aeson writes a ``Scientific`` with a non-negative base-10 exponent as an
    integer, and any other with ``formatScientific Generic Nothing``
    (Data.Scientific): with ``toDecimalDigits`` giving digits ``d1 d2 ...``
    and exponent ``e`` (value = 0.d1d2... * 10^e), exponent form
    ``d1.d2...e(e-1)`` (``d1.0e(e-1)`` for one digit) when ``e < 0`` or
    ``e > 7``, else fixed form. So 0.66 is ``0.66`` but 3/100 is ``3.0e-2``
    (``fixtures/gen-header/active-slot-coeff.txt``: the dev build's text for
    every value ``genActiveSlotCoeff`` draws).
    """
    if value <= 0:
        raise GenHeaderError(f"activeSlotCoeff {value} is not positive")
    den = value.denominator
    twos = fives = 0
    while den % 2 == 0:
        den //= 2
        twos += 1
    while den % 5 == 0:
        den //= 5
        fives += 1
    if den != 1:
        raise GenHeaderError(f"activeSlotCoeff {value} has no finite decimal form")
    places = max(twos, fives)
    if places == 0:
        return str(value.numerator)
    digits = str(value.numerator * 10**places // value.denominator).rstrip("0")
    e = len(digits) - places
    if e < 0 or e > 7:
        return f"{digits[0]}.{digits[1:] or '0'}e{e - 1}"
    if e == 0:
        return f"0.{digits}"
    return f"{digits[:e]}.{digits[e:]}"


class JsonNumber:
    """A JSON number kept as its literal text (no float rounding)."""

    __slots__ = ("text",)

    def __init__(self, text: str) -> None:
        """Keep ``text``, the number's JSON literal."""
        self.text = text

    def __eq__(self, other: object) -> bool:
        return isinstance(other, JsonNumber) and other.text == self.text

    def __hash__(self) -> int:
        return hash(self.text)

    def __repr__(self) -> str:
        return f"JsonNumber({self.text!r})"


def dumps(value: Any) -> str:
    """Compact JSON of ``value``: dicts, lists, strings, ints and :class:`JsonNumber`.

    ``json.dumps`` cannot write a number from its exact decimal text, which
    ``activeSlotCoeff`` needs (Haskell reads it as a ``Scientific``).
    """
    if isinstance(value, JsonNumber):
        return value.text
    if isinstance(value, bool) or value is None:
        return json.dumps(value)
    if isinstance(value, int | str):
        return json.dumps(value)
    if isinstance(value, Mapping):
        items = (f"{json.dumps(str(k))}:{dumps(v)}" for k, v in value.items())
        return "{" + ",".join(items) + "}"
    if isinstance(value, list | tuple):
        return "[" + ",".join(dumps(v) for v in value) + "]"
    raise TypeError(f"cannot write {type(value).__name__} as gen-header JSON")


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise GenHeaderError(f"duplicate JSON key {k!r}")
        out[k] = v
    return out


def _loads(data: bytes | str) -> Any:
    try:
        return json.loads(
            data,
            object_pairs_hook=_no_duplicates,
            parse_float=JsonNumber,
            parse_int=JsonNumber,
            parse_constant=_reject_constant,
        )
    except (ValueError, UnicodeDecodeError) as e:
        if isinstance(e, GenHeaderError):
            raise
        raise GenHeaderError(f"gen-header output is not JSON: {e}") from e


def _reject_constant(name: str) -> Any:
    raise GenHeaderError(f"JSON constant {name} is not gen-header output")


def _word64(value: Any, what: str) -> int:
    if not isinstance(value, JsonNumber) or not re.fullmatch(r"0|[1-9][0-9]*", value.text):
        raise GenHeaderError(f"{what} must be a JSON integer, got {_show(value)}")
    n = int(value.text)
    if n >= _WORD64:
        raise GenHeaderError(f"{what} = {n} does not fit a Word64")
    return n


def _hex(value: Any, what: str, size: int | None = None) -> bytes:
    if not isinstance(value, str) or not re.fullmatch(r"(?:[0-9a-f]{2})*", value):
        raise GenHeaderError(f"{what} must be lowercase hex, got {_show(value)}")
    raw = bytes.fromhex(value)
    if size is not None and len(raw) != size:
        raise GenHeaderError(f"{what} must be {size} bytes, got {len(raw)}")
    return raw


def _fraction(value: Any, what: str) -> Fraction:
    # ToJSON (BoundedRatio b Word64) prints a terminating decimal as a JSON
    # number (cardano-ledger-core BaseTypes.hs:430-436); genActiveSlotCoeff
    # draws n % 100 (Header.hs:422-426), always terminating. The object form
    # for other rationals never occurs here, so it is rejected.
    if not isinstance(value, JsonNumber) or not re.fullmatch(
        r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?", value.text
    ):
        raise GenHeaderError(f"{what} must be a decimal JSON number, got {_show(value)}")
    frac = Fraction(value.text)
    if not 0 < frac <= 1:
        raise GenHeaderError(f"{what} = {frac} is outside the active slot range (0, 1]")
    return frac


def _show(value: Any) -> str:
    return value.text if isinstance(value, JsonNumber) else repr(value)


def _exact_keys(obj: Any, keys: Sequence[str], what: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise GenHeaderError(f"{what} must be a JSON object, got {_show(obj)}")
    missing = [k for k in keys if k not in obj]
    unknown = sorted(set(obj) - set(keys))
    if missing or unknown:
        raise GenHeaderError(f"{what}: missing fields {missing}, unknown fields {unknown}")
    return obj


def _context(obj: Any, what: str) -> GeneratorContext:
    o = _exact_keys(obj, CONTEXT_FIELDS, what)
    counters = o["ocertCounters"]
    if not isinstance(counters, dict):
        raise GenHeaderError(f"{what}.ocertCounters must be a JSON object")
    parsed = tuple(
        (
            _hex(k, f"{what}.ocertCounters key", _KEY_HASH_SIZE),
            _word64(v, f"{what}.ocertCounters[{k}]"),
        )
        for k, v in counters.items()
    )
    return GeneratorContext(
        praos_slots_per_kes_period=_word64(
            o["praosSlotsPerKESPeriod"], f"{what}.praosSlotsPerKESPeriod"
        ),
        praos_max_kes_evo=_word64(o["praosMaxKESEvo"], f"{what}.praosMaxKESEvo"),
        kes_sign_key=_hex(o["kesSignKey"], f"{what}.kesSignKey", _SIZES["kesSignKey"]),
        cold_sign_key=_hex(o["coldSignKey"], f"{what}.coldSignKey", _SIZES["coldSignKey"]),
        vrf_sign_key=_hex(o["vrfSignKey"], f"{what}.vrfSignKey", _SIZES["vrfSignKey"]),
        vrf_vkey_hash=_hex(o["vrfVKeyHash"], f"{what}.vrfVKeyHash", _SIZES["vrfVKeyHash"]),
        nonce=_hex(o["nonce"], f"{what}.nonce", _SIZES["nonce"]),
        ocert_counters=parsed,
        active_slot_coeff=_fraction(o["activeSlotCoeff"], f"{what}.activeSlotCoeff"),
    )


def _mutation(value: Any, what: str) -> Mutation:
    if not isinstance(value, str) or value not in MUTATIONS:
        raise GenHeaderError(f"{what}: unknown Mutation constructor {_show(value)}")
    return value  # type: ignore[return-value]


def parse_context(obj: Any, what: str = "context") -> GeneratorContext:
    """Parse one ``GeneratorContext`` JSON object (as :func:`loads` returns it), strictly."""
    return _context(obj, what)


def loads(data: bytes | str) -> Any:
    """Parse gen-header JSON: numbers stay :class:`JsonNumber`, duplicate keys raise."""
    return _loads(data)


def parse_samples(data: bytes | str) -> tuple[Sample, ...]:
    """Parse ``generate``'s JSON (``ToJSON Sample``, Header.hs:137-142), strictly."""
    top = _loads(data)
    if not isinstance(top, list):
        raise GenHeaderError("gen-header generate must print a JSON array")
    out = []
    for i, item in enumerate(top):
        what = f"sample[{i}]"
        if not isinstance(item, list) or len(item) != 2:
            raise GenHeaderError(f"{what} must be a [context, header] pair")
        context = _context(item[0], f"{what}.context")
        mh = _exact_keys(item[1], ("header", "mutation"), f"{what}.mutatedHeader")
        header = _hex(mh["header"], f"{what}.header")
        if not header:
            raise GenHeaderError(f"{what}.header is empty")
        out.append(Sample(context, header, _mutation(mh["mutation"], f"{what}.mutation")))
    return tuple(out)


def encode_samples(samples: Sequence[Sample]) -> bytes:
    """The JSON ``validate`` reads (``FromJSON Sample``, Header.hs:140-142, :296-307)."""
    doc = [
        [s.context.to_json(), {"header": s.header.hex(), "mutation": s.mutation}] for s in samples
    ]
    return dumps(doc).encode() + b"\n"


# --------------------------------------------------------------------------
# validate's output: Haskell `show`
# --------------------------------------------------------------------------

_MUT = "|".join(MUTATIONS)
_VALID = re.compile(rf"Valid ({_MUT})")
_INVALID = re.compile(rf'Invalid ({_MUT}) ("(?:[^"\\]|\\.)*")')

_ASCII = (
    "NUL SOH STX ETX EOT ENQ ACK BEL BS HT LF VT FF CR SO SI DLE DC1 DC2 DC3 "
    "DC4 NAK SYN ETB CAN EM SUB ESC FS GS RS US SP"
).split()
_NAMED = {name: chr(i) for i, name in enumerate(_ASCII)} | {"DEL": "\x7f"}
_SINGLE = {
    "a": "\a",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
    "\\": "\\",
    '"': '"',
    "'": "'",
}
# Longest names first, so "SOH" is not read as "SO" + "H" (Haskell lexes
# the longest match too: GHC.Read lexCharE).
_NAMED_RE = "|".join(sorted(_NAMED, key=len, reverse=True))
_ESCAPE = re.compile(
    rf"\\(?:(?P<single>[abfnrtv\\\"'])|(?P<amp>&)|(?P<dec>[0-9]+)|x(?P<hex>[0-9a-fA-F]+)"
    rf"|o(?P<oct>[0-7]+)|\^(?P<ctl>[@A-Z\[\\\]^_])|(?P<named>{_NAMED_RE}))"
)


def decode_haskell_string(literal: str) -> str:
    """Decode a Haskell string literal as ``show :: String -> String`` prints it.

    Handles every escape ``showLitString`` emits (GHC.Show) and the rest of
    the Haskell 2010 escape grammar; anything else raises. ``showLitChar``
    escapes every character outside ``' '`` .. ``'~'``, so a raw control or
    non-ASCII character is not ``show`` output and raises too.
    """
    if len(literal) < 2 or literal[0] != '"' or literal[-1] != '"':
        raise GenHeaderError(f"not a Haskell string literal: {literal!r}")
    body = literal[1:-1]
    out: list[str] = []
    i = 0
    while i < len(body):
        c = body[i]
        if c == '"':
            raise GenHeaderError(f"unescaped quote in Haskell string literal: {literal!r}")
        if not " " <= c <= "~":
            raise GenHeaderError(f"unescaped character {c!r} in Haskell string literal")
        if c != "\\":
            out.append(c)
            i += 1
            continue
        m = _ESCAPE.match(body, i)
        if m is None:
            raise GenHeaderError(f"bad escape at {i} in Haskell string literal: {literal!r}")
        if m["single"] is not None:
            out.append(_SINGLE[m["single"]])
        elif m["dec"] is not None:
            out.append(_codepoint(int(m["dec"]), literal))
        elif m["hex"] is not None:
            out.append(_codepoint(int(m["hex"], 16), literal))
        elif m["oct"] is not None:
            out.append(_codepoint(int(m["oct"], 8), literal))
        elif m["ctl"] is not None:
            out.append(chr(ord(m["ctl"]) - 64))
        elif m["named"] is not None:
            out.append(_NAMED[m["named"]])
        i = m.end()  # \& is the empty string
    return "".join(out)


def _codepoint(n: int, literal: str) -> str:
    if n > 0x10FFFF:
        raise GenHeaderError(f"character escape out of range in {literal!r}")
    return chr(n)


def parse_validation(text: bytes | str, samples: Sequence[Sample]) -> tuple[ValidationResult, ...]:
    """Parse ``validate``'s lines and pair them with the ``samples`` sent.

    Exactly one line per sample, each naming the sample's own mutation.
    """
    if isinstance(text, bytes):
        try:
            text = text.decode("utf-8")
        except UnicodeDecodeError as e:
            raise GenHeaderError(f"gen-header validate printed non-UTF-8 output: {e}") from e
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if len(lines) != len(samples):
        raise GenHeaderError(
            f"gen-header validate printed {len(lines)} lines for {len(samples)} samples"
        )
    out = []
    for i, (line, sample) in enumerate(zip(lines, samples, strict=True)):
        if m := _VALID.fullmatch(line):
            result = ValidationResult(True, m[1], None)  # type: ignore[arg-type]
        elif m := _INVALID.fullmatch(line):
            result = ValidationResult(False, m[1], decode_haskell_string(m[2]))  # type: ignore[arg-type]
        else:
            raise GenHeaderError(f"validate line {i} is not a ValidationResult: {line!r}")
        if result.mutation != sample.mutation:
            raise GenHeaderError(
                f"validate line {i} is for {result.mutation}, the sample is {sample.mutation}"
            )
        out.append(result)
    return tuple(out)


def parse_versions(data: bytes | str) -> dict[str, Any]:
    """Parse and check the image's ``versions.json`` (written by the Dockerfile)."""
    try:
        doc = json.loads(data, object_pairs_hook=_no_duplicates)
    except ValueError as e:
        if isinstance(e, GenHeaderError):
            raise
        raise GenHeaderError(f"gen-header versions.json is not JSON: {e}") from e
    doc = _exact_keys(doc, ("compiler", "packages"), "versions.json")
    if doc["compiler"] != _EXPECTED_COMPILER:
        raise GenHeaderError(f"gen-header was built with {doc['compiler']!r}, not ghc-9.6.7")
    packages = _exact_keys(doc["packages"], tuple(EXPECTED_VERSIONS), "versions.json packages")
    wrong = {k: v for k, v in packages.items() if v != EXPECTED_VERSIONS[k]}
    if wrong:
        raise GenHeaderError(f"gen-header links unexpected versions {wrong}")
    return doc


# --------------------------------------------------------------------------
# Running the image
# --------------------------------------------------------------------------

#: ``runner(argv, stdin) -> (returncode, stdout, stderr)``.
Runner = Callable[[Sequence[str], bytes | None], tuple[int, bytes, bytes]]


def _docker_runner(argv: Sequence[str], stdin: bytes | None) -> tuple[int, bytes, bytes]:
    proc = subprocess.run(list(argv), input=stdin, capture_output=True, check=False)
    return proc.returncode, proc.stdout, proc.stderr


def _check_count(count: Any) -> None:
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise GenHeaderError(f"count must be a positive integer, got {count!r}")


def _check_seed(seed: Any) -> None:
    if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= SEED_MAX:
        raise GenHeaderError(f"seed must be an integer in [0, 2^63 - 1], got {seed!r}")


class GenHeader:
    """Haskell's gen-header (and our seeded exporter) in the pinned ledger-oracle image.

    The constructor checks the image (:func:`ledger.require_pinned`) and
    every command runs that image ID with ``--network none``. ``runner``
    replaces ``subprocess`` (tests).
    """

    def __init__(self, image: str = DEFAULT_IMAGE, *, runner: Runner | None = None) -> None:
        """Check ``image`` and keep its ID (raises unless pinned or dev-allowed)."""
        self.image_id: str = ledger.require_pinned(image)
        self.pinned: bool = ledger.is_pinned(self.image_id)
        self._run = runner or _docker_runner

    def _docker(self, entrypoint: str, *args: str, stdin: bytes | None = None) -> bytes:
        argv = ["docker", "run", "--rm", "--network", "none"]
        if stdin is not None:
            argv.append("-i")
        argv += ["--entrypoint", entrypoint, self.image_id, *args]
        code, out, err = self._run(argv, stdin)
        if code != 0:
            tail = err.decode(errors="replace").strip()[-2000:]
            raise GenHeaderError(f"{entrypoint} {' '.join(args)} exited {code}: {tail}")
        return out

    def version(self) -> dict[str, Any]:
        """The compiler and package versions the gen-header plan resolved (checked)."""
        return parse_versions(self._docker("cat", VERSIONS_PATH))

    def generate_raw(self, count: int) -> bytes:
        """``gen-header generate --count count``: Haskell's JSON, unparsed."""
        _check_count(count)
        return self._docker("gen-header", "generate", "--count", str(count))

    def generate(self, count: int) -> tuple[Sample, ...]:
        """``count`` samples sharing one generator context (fresh QuickCheck seed)."""
        samples = parse_samples(self.generate_raw(count))
        if len(samples) != count:
            raise GenHeaderError(f"gen-header generate printed {len(samples)} of {count} samples")
        return samples

    def generate_seeded_raw(self, seed: int, count: int) -> bytes:
        """``gen-header-seeded --seed seed --count count``: generate's JSON, unparsed."""
        _check_count(count)
        _check_seed(seed)
        return self._docker(SEEDED_ENTRYPOINT, "--seed", str(seed), "--count", str(count))

    def generate_seeded(self, seed: int, count: int) -> tuple[Sample, ...]:
        """``count`` samples from Haskell's generator run with QuickCheck seed ``seed``."""
        samples = parse_samples(self.generate_seeded_raw(seed, count))
        if len(samples) != count:
            raise GenHeaderError(
                f"gen-header-seeded printed {len(samples)} of {count} samples (seed {seed})"
            )
        return samples

    def validate(self, samples: Sequence[Sample]) -> tuple[ValidationResult, ...]:
        """Haskell's verdict on each sample, in order."""
        if not samples:
            return ()
        out = self._docker("gen-header", "validate", stdin=encode_samples(samples))
        return parse_validation(out, samples)
