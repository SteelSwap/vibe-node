"""A small Imp-style harness for the LEDGER and MEMPOOL transcriptions (M7.4.21).

Haskell's Imp tests (cardano-ledger 8af7a3a9, eras/conway/impl/testlib/Test/Cardano/
Ledger/Conway/ImpTest.hs) build signed transactions and submit them through ``applyTx``
(``trySubmitTx``) or the LEDGER rule. :class:`TxImp` does the same with vibe's rules:

* the starting state is a real one, the devnet mempool state that cardano-node 11.2.4
  judged the frozen apply_tx vectors against (``apply_tx.meta.json``, ``mempool_start``:
  the ticked ``NewEpochState`` at slot 1350, protocol version 10);
* every transaction is CBOR written after the Conway CDDL
  (vendor/cardano-ledger/eras/conway/impl/cddl/data/conway.cddl), signed with ed25519
  keys made from a counter (``freshKeyHash``; vibe's DSIGN), decoded with vibe's Conway
  decoder and given to
  :func:`vibe.cardano.ledger.api.mempool.apply_tx_with_full_validation` (MEMPOOL) or to
  the LEDGER rule alone (``submitTx`` in a block);
* ``freshFundedTxIn`` (ImpTest.hs) puts a 10,000-ada output to the harness's payment key
  in the UTxO directly.

Where the Imp test lets epochs pass to reach a state, the harness writes the state:
``submitAndExpireProposalToMakeReward`` (a reward balance) is :meth:`TxImp.set_balance`,
an expired DRep is :meth:`TxImp.set_drep_expiry`, a protocol version is
:meth:`TxImp.set_pv` (no reward update or epoch boundary runs; the checks under test
read these fields only).
"""

from __future__ import annotations

import dataclasses
import hashlib
from collections.abc import Sequence
from typing import Any

import cbor2

from vibe.cardano.core_types import TxId, TxIn, TxOut
from vibe.cardano.crypto.dsign import ed25519_derive_vk, ed25519_sign, gen_key_dsign
from vibe.cardano.ledger.api import mempool
from vibe.cardano.ledger.core.base_types import ProtVer
from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.core.state.utxo import UTxO
from vibe.cardano.ledger.core.tx_out import tx_out_from_wire

from .._apply_tx_rows import META

FUND = 10_000_000_000
FEE = 1_000_000


def h28(data: bytes) -> bytes:
    return hashlib.blake2b(data, digest_size=28).digest()


def h32(data: bytes) -> bytes:
    return hashlib.blake2b(data, digest_size=32).digest()


def cset(items: Sequence[Any]) -> cbor2.CBORTag:
    """``#6.258([...])``, the tagged set of the Conway CDDL."""
    return cbor2.CBORTag(258, list(items))


class Key:
    """An ed25519 key pair made from a counter (``freshKeyHash``)."""

    def __init__(self, n: int) -> None:
        self.sk = gen_key_dsign(h32(b"m7.4.21-imp-%d" % n))
        self.vk = bytes(ed25519_derive_vk(self.sk))
        self.key_hash = h28(self.vk)

    def credential(self) -> Any:
        from vibe.cardano.ledger.core.credential import key_hash_obj

        return key_hash_obj(self.key_hash)

    def cred(self) -> list[Any]:
        """``[0, addr_keyhash]``: a key credential on the wire."""
        return [0, self.key_hash]

    def reward_address(self) -> bytes:
        """A testnet reward address (header ``0xe0``, Address.hs ``putAccountAddress``)."""
        return b"\xe0" + self.key_hash

    def address(self) -> bytes:
        """A testnet enterprise address (header ``0x60``)."""
        return b"\x60" + self.key_hash

    def witness(self, body_hash: bytes) -> list[bytes]:
        return [self.vk, bytes(ed25519_sign(self.sk, body_hash))]


class TxImp:
    """The devnet mempool state, a payment key and ``submit``."""

    def __init__(self, pv: int = 10) -> None:
        from vibe.cardano.ledger.eras.shelley.ledger_state import decode_new_epoch_state
        from vibe.tools.conformance.txdiff import devnet_globals

        start = META["mempool_start"]
        nes = decode_new_epoch_state(bytes.fromhex(start["nes_cbor"]))
        self.globals = devnet_globals()
        self.env = mempool.mk_mempool_env(nes, start["slot"])
        self.state = mempool.mk_mempool_state(nes)
        self._n = 0
        self.payer = self.fresh_key()
        self.address = self.payer.address()
        self.set_pv(pv)

    # -- state ----------------------------------------------------------------------------

    @property
    def pparams(self) -> Any:
        return self.env.ledger_pp

    @property
    def gov_state(self) -> Any:
        return self.state.ls_utxo_state.utxos_gov_state

    @property
    def cert_state(self) -> Any:
        return self.state.ls_cert_state

    @property
    def epoch(self) -> int:
        return int(self.globals.epoch_info.epoch_info_epoch(self.env.ledger_slot_no))

    def _set_utxo_state(self, **fields: Any) -> None:
        us = dataclasses.replace(self.state.ls_utxo_state, **fields)
        self.state = dataclasses.replace(self.state, ls_utxo_state=us)

    def set_gov_state(self, gov: Any) -> None:
        self._set_utxo_state(utxos_gov_state=gov)

    def set_cert_state(self, cs: Any) -> None:
        self.state = dataclasses.replace(self.state, ls_cert_state=cs)

    def set_pparams(self, **fields: Any) -> None:
        """``modifyPParams``: the environment's and the gov state's current pparams."""
        pp = dataclasses.replace(self.pparams, **fields)
        self.env = dataclasses.replace(self.env, ledger_pp=pp)
        self.set_gov_state(dataclasses.replace(self.gov_state, cgs_cur_pparams=pp))

    def set_pv(self, major: int) -> None:
        self.set_pparams(cpp_protocol_version=ProtVer(major, 0))

    def set_balance(self, c: Any, balance: int) -> None:
        """The reward balance ``submitAndExpireProposalToMakeReward`` leaves."""
        from vibe.cardano.ledger.eras.shelley.rules.pool_reap import with_cert_state

        cs = self.cert_state
        accounts = cs.dstate.ds_accounts
        st = accounts.accounts_map[c]
        accounts2 = accounts.with_delta({c: dataclasses.replace(st, balance=CompactCoin(balance))})
        self.set_cert_state(
            with_cert_state(cs, dstate=dataclasses.replace(cs.dstate, ds_accounts=accounts2))
        )

    def balance(self, c: Any) -> int:
        return self.cert_state.dstate.ds_accounts.accounts_map[c].balance.un_compact_coin

    def set_drep_expiry(self, c: Any, epoch: int) -> None:
        """An expired DRep (``passNEpochs`` past its ``drepExpiry``)."""
        cs = self.cert_state
        vs = cs.vstate
        dreps = vs.vs_dreps.copy()
        dreps.apply_delta({c: dataclasses.replace(dreps[c], drep_expiry=epoch)})
        self.set_cert_state(
            dataclasses.replace(cs, conway_cert_v_state=dataclasses.replace(vs, vs_dreps=dreps))
        )

    def utxo_has(self, txin: Any) -> bool:
        return txin in self.state.ls_utxo_state.utxos_utxo.un_utxo

    # -- keys and outputs -----------------------------------------------------------------

    def fresh_key(self) -> Key:
        self._n += 1
        return Key(self._n)

    def add_output(self, out: Any) -> TxIn:
        """An output (its wire form, ``[addr, coin]`` or the post-Alonzo map) in the UTxO
        under a fresh ``TxIn`` (no transaction made it).
        """
        self._n += 1
        txin = TxIn(TxId(h32(b"m7.4.21-in-%d" % self._n)), 0)
        utxo = dict(self.state.ls_utxo_state.utxos_utxo.un_utxo)
        utxo[txin] = tx_out_from_wire(TxOut.from_cbor(cbor2.dumps(out)))
        self._set_utxo_state(utxos_utxo=UTxO(utxo))
        return txin

    def fresh_funded_tx_in(self) -> TxIn:
        """``freshFundedTxIn``: a 10,000-ada output to the payment key."""
        return self.add_output([self.address, FUND])

    # -- transactions ---------------------------------------------------------------------

    def tx(
        self,
        *,
        inputs: Sequence[TxIn] | None = None,
        signers: Sequence[Key] = (),
        deposits: int = 0,
        refunds: int = 0,
        fee: int = FEE,
        spent: int | None = None,
        witnesses: dict[int, Any] | None = None,
        **body: Any,
    ) -> bytes:
        """A balanced transaction paying the change to the payment key, signed by it and by
        ``signers``: its CBOR. ``body`` takes the body's other fields by key number (``k4``
        certificates, ``k5`` withdrawals as ``{reward address: coin}``, ``k18`` reference
        inputs, ``k19`` votes, ``k20`` proposals, ``k21`` the treasury value);
        ``witnesses`` adds witness-set fields by key. The change balances ``spent``
        (default: every input's 10,000 ada), as Imp's ``fixupTx`` balances against the
        inputs the UTxO still holds.
        """
        ins = list(inputs) if inputs is not None else [self.fresh_funded_tx_in()]
        fields = {int(k[1:]): v for k, v in body.items()}
        withdrawn = sum(fields.get(5, {}).values())
        change = (
            (FUND * len(ins) if spent is None else spent) + withdrawn + refunds - deposits - fee
        )
        b: dict[int, Any] = {
            0: cset([[bytes(i.transaction_id), i.index] for i in ins]),
            1: [[self.address, change]],
            2: fee,
        }
        for k, v in fields.items():
            b[k] = cset([[bytes(i.transaction_id), i.index] for i in v]) if k == 18 else v
        body_bytes = cbor2.dumps(dict(sorted(b.items())))
        bh = h32(body_bytes)
        wits: dict[int, Any] = {0: [k.witness(bh) for k in (self.payer, *signers)]}
        wits.update(witnesses or {})
        return (
            b"\x84"
            + body_bytes
            + cbor2.dumps(dict(sorted(wits.items())))
            + cbor2.dumps(True)
            + cbor2.dumps(None)
        )

    @staticmethod
    def decode(cbor: bytes) -> Any:
        from vibe.cardano.binary.decoding import Version, decode_full_decoder
        from vibe.cardano.ledger.eras.conway.tx import decode_conway_tx

        # The node decodes a ``GenTx`` at Conway's ``eraProtVerLow`` (consensus
        # Shelley/Ledger/Mempool.hs:285-290).
        return decode_full_decoder(Version(9), "Tx", decode_conway_tx, cbor)

    @staticmethod
    def tx_id(cbor: bytes) -> bytes:
        """``txIdTx``: the blake2b-256 of the body's bytes."""
        return bytes(TxImp.decode(cbor).tx_id())

    def try_submit(self, cbor: bytes) -> Any:
        """``trySubmitTx``: MEMPOOL; the new state on success, else the ``ApplyTxError``."""
        out = mempool.apply_tx_with_full_validation(
            self.globals, self.env, self.state, self.decode(cbor)
        )
        if isinstance(out, mempool.ApplyTxError):
            return out
        self.state = out[0]
        return out[0]

    def submit(self, cbor: bytes) -> bytes:
        """``submitTx_``: MEMPOOL accepts; the state moves on. Returns the TxId."""
        out = self.try_submit(cbor)
        assert not isinstance(out, mempool.ApplyTxError), out.failures
        return self.tx_id(cbor)

    def submit_failing(self, cbor: bytes, expected: Sequence[Any]) -> None:
        """``submitFailingTx``: exactly these LEDGER failures (typed and as CBOR); the
        state is unchanged.
        """
        before = self.state
        out = self.try_submit(cbor)
        assert isinstance(out, mempool.ApplyTxError), "the transaction was accepted"
        assert list(out.failures) == list(expected), out.failures
        assert out.to_cbor() == mempool.ApplyTxError(tuple(expected)).to_cbor()
        assert self.state is before

    def apply_ledger(self, cbor: bytes) -> Any:
        """The LEDGER rule alone (a transaction in a block: ``submitTx`` with no MEMPOOL)."""
        from vibe.cardano.ledger.eras.conway.rules.ledger import LEDGER, conway_mk_st_ann_tx
        from vibe.cardano.ledger.small_steps import (
            GLOBAL_ASSERTION_POLICY,
            TRC,
            VALIDATE_ALL,
            ApplySTSOpts,
            EventPolicy,
            STSFailures,
            apply_sts_opts_either,
        )

        g = self.globals
        st_ann_tx = conway_mk_st_ann_tx(
            g.epoch_info,
            g.system_start,
            self.pparams,
            self.state.ls_utxo_state.utxos_utxo,
            {},
            self.decode(cbor),
        )
        opts = ApplySTSOpts(
            GLOBAL_ASSERTION_POLICY, VALIDATE_ALL, EventPolicy.EVENT_POLICY_DISCARD
        )
        out = apply_sts_opts_either(LEDGER, opts, TRC(self.env, self.state, st_ann_tx), g)
        if isinstance(out, STSFailures):
            return mempool.ApplyTxError(tuple(out.failures))
        self.state = out
        return out
