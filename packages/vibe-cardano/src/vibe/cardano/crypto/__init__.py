"""vibe.cardano.crypto: cryptographic primitives for Cardano consensus.

Submodules (import from them directly; this package re-exports nothing so that
importing a contract module never pulls in implementation code, rework plan
§2.2 layering guard):

* ``dsign``: Ed25519 DSIGN contract (``Cardano.Crypto.DSIGN.Class``).
* ``kes``: Sum6KES key-evolving signatures (``Cardano.Crypto.KES.Class``).
* ``vrf``: ECVRF-ED25519-SHA512-Elligator2 (``Cardano.Crypto.VRF.Class`` /
  ``Cardano.Crypto.VRF.Praos``).
* ``ocert``: operational certificates (``Cardano.Protocol.TPraos.OCert``).
* ``kes_serialization``: KES sign-key byte format.
* ``text_envelope``: strict decoders for KES/VRF/cold key and opcert files.
* ``_sodium``: the mandatory native extension behind ``vrf`` (the Praos VRF of
  the libsodium commit cardano-node 11.2.4 pins). ``dsign`` (and through it
  ``kes`` and ``ocert``) uses PyNaCl instead.
"""
