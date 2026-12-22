# Haskell-written VolatileDB file (preview)

`blocks-6.dat` exactly as a cardano-node 11.2.4 preview relay wrote it in its
`db/volatile/` directory. It is the byte-level oracle for
`vibe.cardano.storage.volatile_db` (module M7.2.5): opening it must parse every
block with no truncation, and putting the same blocks, in file order, into an
empty VolatileDB must write a byte-identical `blocks-0.dat`.

| File | Size | Blocks | Era | Slots | Block numbers |
|---|---|---|---|---|---|
| `blocks-6.dat` | 1,073,606 bytes | 774 | Conway (disk tag 7) | 131,279,202 – 131,298,368 | 4,983,433 – 4,984,194 |

The file was copied read-only while the node was still appending to it (it is
the relay's current write file: 774 of 1000 blocks). The copy happened to end
on a block boundary, so its last block is complete: `test_fixture.py` checks
that, and the crash-cut tests derive torn copies from it in a temporary
directory. The fixture itself is never edited.

The blocks are in the order the relay received them, not in slot order, and
include forks: 12 predecessors have two or more successors in the file, and one block's
predecessor is not in the file. File numbers say nothing about the blocks
inside (`Impl.hs:82-91`); the relay's other volatile files are not part of the
fixture.

## SHA-256

```text
fd36ee4d01e8a36bd5d8856ea126fd1af871662a158cea87d9ff153476d23986  blocks-6.dat
```
