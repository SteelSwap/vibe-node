# Ledger

Ledger rules and types. The M7 rework rebuilds the ledger as a module-by-module
port of cardano-ledger 1.24 (cardano-node 11.2.4): one Python module per
Haskell module, under `vibe.cardano.ledger.core` (cardano-ledger-core),
`vibe.cardano.ledger.eras.<era>` (cardano-ledger-`<era>`),
`vibe.cardano.ledger.small_steps` (small-steps) and `vibe.cardano.ledger.api`.

The pages below start with the **contract modules**: the Haskell-named types
and entry points other systems code against. The base types, `Coin` and their
CBOR codecs (byte-exact against vendored Haskell goldens) and the STS
interpreter (ported clause by clause; its failure order is confirmed by the
`ApplyTxError` goldens in m7.4.21) are implemented in m7.4.1; the Conway
protocol parameters, their CBOR/JSON codecs and `ppuWellFormed` in m7.4.2. Entry points
that still raise `NotImplementedError` are filled in by the ledger module
named in their docstring. None of them is wired into the running node yet;
ledger validation goes live only at checkpoint C2 (see the
[rework plan](../../../development/rework-plan.md)).

```mermaid
flowchart LR
  BT["core.base_types<br/>Cardano.Ledger.BaseTypes"] --> PP["eras.conway.pparams<br/>Cardano.Ledger.Conway.PParams"]
  C["core.coin<br/>Cardano.Ledger.Coin"] --> PP
  SS["small_steps<br/>Control.State.Transition.Extended"] --> MP["api.mempool<br/>Shelley.API.Mempool"]
  SS --> V["eras.shelley.api.validation<br/>Shelley.API.Validation"]
  PP --> MP
  BT --> V
```

## Contract modules

### Base types

`Nonce`, `ProtVer`, `Network`, the bounded rationals (`UnitInterval`, …),
`ActiveSlotCoeff`, `Url`/`DnsName`/`Port`, `EpochInterval`, `TxIx`/`CertIx`, `NonZero`,
`BlocksMade`, `Mismatch` and `Globals`, each defined once.

::: vibe.cardano.ledger.core.base_types
    options:
      show_source: false
      members_order: source

### Coin

::: vibe.cardano.ledger.core.coin
    options:
      show_source: false
      members_order: source

### STS framework

::: vibe.cardano.ledger.small_steps
    options:
      show_source: false
      members_order: source

### Conway protocol parameters

`ConwayPParams`, `PParamsUpdate`, the voting thresholds and parameter groups,
`apply_pp_update` and `pp_u_well_formed`; one `ERA_PPARAMS` table (`eraPParams`)
drives the CBOR and JSON codecs.

::: vibe.cardano.ledger.eras.conway.pparams
    options:
      show_source: false
      members_order: source

### Conway governance state

`ConwayGovState` and what it holds: the active proposals (`Proposals`, an
insertion-ordered map of `GovActionState` plus one proposal tree per purpose),
`EnactState`, `RatifyState`, `Committee`, `FuturePParams` (in
`vibe.cardano.ledger.core.state.governance`) and the DRep pulser's completed form. Every record round-trips the cardano-ledger-api query goldens and
the consensus `LedgerState_Conway` disk golden byte for byte (m7.4.3); the
`Proposals` tree operations carry the properties of Haskell's `Proposals` and
`GovActionReorderSpec` test suites.

::: vibe.cardano.ledger.eras.conway.governance.state
    options:
      show_source: false
      members_order: source

::: vibe.cardano.ledger.eras.conway.governance.proposals
    options:
      show_source: false
      members_order: source

::: vibe.cardano.ledger.eras.conway.governance.enact
    options:
      show_source: false
      members_order: source

### Mempool API

::: vibe.cardano.ledger.api.mempool
    options:
      show_source: false
      members_order: source

### State query API

The pure `query*` functions local state query answers with, over a `NewEpochState`
(`Cardano.Ledger.Api.State.Query`, M7.4.20), their result codecs, and the wallet's
`getNonMyopicMemberRewards` with PoolRank's query-side ranking. The 24
cardano-ledger-api Conway query goldens are rebuilt from the Haskell example states in
`packages/vibe-cardano/tests/ledger/api/`.

::: vibe.cardano.ledger.api.state_query
    options:
      show_source: false
      members_order: source

::: vibe.cardano.ledger.api.query_codec
    options:
      show_source: false
      members_order: source

::: vibe.cardano.ledger.eras.shelley.api.wallet
    options:
      show_source: false
      members_order: source

### Block validation API

::: vibe.cardano.ledger.eras.shelley.api.validation
    options:
      show_source: false
      members_order: source

### Conway protocol-version gates

Every `pvMajor` branch of the Conway ledger as a named predicate, with the
PV 9-12 table pinned in `tests/ledger/eras/test_conway_pv_gates.py`.

::: vibe.cardano.ledger.eras.conway.era
    options:
      show_source: false
      members_order: source

### Non-integral arithmetic

`exp'` and `ln'` at the ledger's 34-digit fixed point, matching on every
digit the reference vectors that cardano-ledger ships next to the Haskell
`non-integral` library (`libs/non-integral/reference`, produced by its GMP
reference implementation).
`mkActiveSlotCoeff` uses `ln'`.

::: vibe.cardano.ledger.non_integral
    options:
      show_source: false
      members_order: source

## Legacy modules

These predated the rework and were deleted module by module as the port replaced them
(rework plan §6). M7.4.26 (ledger-legacy-removal) deleted the last ones documented
here: the lenient certificate path `ledger/delegation.py`, `ledger/shelley_delegation.py`
(`DelegationState`) and `ledger/stake_credential.py`. Certificates go through the ported
CERTS, CERT, DELEG, POOL and GOVCERT rules (above), which the node's ChainSel runs since
the M7.6.9d ChainDB cutover.
