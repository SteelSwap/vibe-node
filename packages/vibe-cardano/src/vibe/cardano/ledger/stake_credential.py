"""Stake-credential extraction from Cardano addresses.

Used by the per-block ``cred_stakes`` maintenance path (VNODE-416, Stage 2)
to convert UTxO movements into per-credential balance deltas. The bootstrap
seeds ``node_kernel._cred_stakes`` from the Mithril snapshot's mark-snapshot
``cred -> coin`` map; this module is what keeps it current as new blocks
apply UTxO creates/consumes.

Address types we care about (CIP-0019):

* **Base** (header type 0..3) — has a 28-byte stake credential
  (key-hash or script-hash) at bytes ``[29:57]`` of the raw address.
* **Pointer** (4, 5) — stake credential is a *pointer* to a stake-cert on
  chain rather than a hash. We don't resolve these — stake under pointer
  addresses is rare on preview and is treated as un-tracked.
* **Enterprise** (6, 7) — no stake credential; UTxOs at enterprise
  addresses don't contribute to any pool's stake.
* **Reward** (14, 15) — not a UTxO address.
* **Byron** (8) — legacy, no Shelley-style stake credential.

We accept either a raw ``Address`` object (preferred — no parsing needed)
or a bech32 / hex string (which we decode back via pycardano).
"""

from __future__ import annotations

from typing import Any

from pycardano import Address


def extract_stake_credential(address: Any) -> bytes | None:
    """Return the 28-byte stake credential hash for an address, or None.

    Returns None for any address that does not carry a Shelley-style
    stake credential (enterprise, pointer, Byron, malformed, reward).

    Pointer addresses (``StakeRefPtr``) return None, so their outputs add no
    stake. That is Conway's rule: ``applyUTxOConwayInstantStake`` counts only
    ``StakeRefBase`` outputs (vendor/cardano-ledger/eras/conway/impl/src/
    Cardano/Ledger/Conway/State/Stake.hs:114-120 at 8af7a3a9). Pre-Conway eras
    count pointers; the node validates Conway only. This is the legacy
    ``_cred_stakes`` path (VNODE-416), not ``ConwayInstantStake``.

    Args:
        address: A pycardano ``Address`` instance, or a string in bech32
            (``addr1...`` / ``addr_test1...``) or hex form.

    Returns:
        28-byte credential hash, or None if the address has no stake part.
    """
    if address is None:
        return None

    addr: Address | None
    if isinstance(address, Address):
        addr = address
    elif isinstance(address, str):
        if not address:
            return None
        try:
            addr = Address.from_primitive(address)
        except Exception:
            return None
    elif isinstance(address, (bytes, bytearray)):
        try:
            addr = Address.from_primitive(bytes(address))
        except Exception:
            return None
    else:
        return None

    staking = addr.staking_part
    if staking is None:
        return None

    payload = getattr(staking, "payload", None)
    if not isinstance(payload, (bytes, bytearray)) or len(payload) != 28:
        return None
    return bytes(payload)


def apply_utxo_deltas(
    cred_stakes: dict[bytes, int],
    consumed: list[tuple[bytes | None, int]],
    created: list[tuple[bytes | None, int]],
) -> None:
    """Apply per-block UTxO movements to a ``cred_stakes`` map in place.

    Each entry is ``(stake_credential_hash_or_None, lovelace_value)``.
    Entries with ``None`` credential (enterprise / un-staked) are skipped.
    Credentials whose balance drops to zero are removed from the map.

    The caller is responsible for ensuring ``consumed`` and ``created``
    correspond to the same atomic block; this function is purely arithmetic
    and does not perform rollback bookkeeping.

    Symmetry property: ``apply_utxo_deltas(state, a, b)`` followed by
    ``apply_utxo_deltas(state, b, a)`` is a no-op modulo entries whose
    balance reached exactly 0 (which are pop'd from the map by the
    first call and would not be re-added by the second since the
    consume of a 0-balance is silently skipped). The Phase 2B rollback
    journal exploits this symmetry by replaying entries with swapped
    args (see ``NodeKernel.unwind_journal``).

    Args:
        cred_stakes: Mutated in place. Maps 28-byte stake credential hash
            to lovelace balance.
        consumed: List of ``(cred, value)`` for UTxOs being removed.
        created: List of ``(cred, value)`` for UTxOs being added.
    """
    for cred, value in consumed:
        if cred is None or value <= 0:
            continue
        new = cred_stakes.get(cred, 0) - int(value)
        if new <= 0:
            cred_stakes.pop(cred, None)
        else:
            cred_stakes[cred] = new

    for cred, value in created:
        if cred is None or value <= 0:
            continue
        cred_stakes[cred] = cred_stakes.get(cred, 0) + int(value)
