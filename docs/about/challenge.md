# The Challenge

This project is a response to **Pi Lanningham's (Quantumplation) open challenge** to vibe-code an alternative Cardano node from scratch. Elder Millenial accepted it the same day ("Deal", [2026-03-14](https://x.com/ElderM/status/2032810440481243622)), and this repository's first commit landed that day too.

## The original post (verbatim)

Posted **2026-03-14 01:57 UTC**: <https://x.com/Quantumplation/status/2032637257371328665>

> Open challenge to anyone:
>
> Vibe-code an alternative Cardano node from scratch in any language except Haskell (could probably allow haskell as well, but there's too much risk that it's just a straight fork).
>
> Vibe-coded will mean that:
> 1) the entire git history is visible from the start of the project
> 2) 90% of commits include their model and prompt in the commit message, with a "Coauthored by" tag-line from the model, such as what Claude code sometimes attaches
> 3) if it is written in the language of an existing alternative node effort (rust, go, typescript, C++, C#, etc.) then the MOSS and JPlag scores indicate low structural similarity
> 4) the above two are subject to reasonable third party remediation
>
> Deliver a spec-compliant block producing node ready for main net any time before Amaru or Dingo claim to have done this, or the next year, whichever is later.
>
> This means it supports all node-to-node miniprotocols and all node-to-client miniprotocols implemented by the haskell node at the time you make the claim, matches or beats the Haskell node in average memory usage across 10 days, agrees on tip selection to within a generous 2160 slots for the entirety of that 10 days, can recover without human intervention from a power-loss event at any time, and agrees with the Haskell node on all block, validity, chain-tip selection behavior.
>
> Give me a 1 month grace period in case I'm busy with other obligations, before I start testing your node. Then, from the time I start testing, give me 5 days.
>
> If, in those 5 days, I *am* able to:
> 1) get your node running and sync from either a recent mainnet mithril snapshot or genesis up to tip and
> 2) produce a valid block accepted by other nodes on preview or preprod
> 3) Execute the node to client blockfetch and txsubmission miniprotocols
> 4) get your node running in a private testnet including 2 other haskell nodes
>
> and I *cannot* either:
> 1) find a transaction for which your node and the haskell node disagree on the validity, or
> 2) find a block for which your node and the haskell node disagree on the validity, or
> 3) find a sequence of blocks produced by the devnet for which your node disagrees with the haskell node on the correct consensus tip
>
> I will personally pay you $5000 in USDCx or USDM, and vehemently campaign alongside you for retroactive funding from the treasury at the same market rates being proposed by any of the current funding proposals.
>
> I would offer more, but I've been making below market rate for my skills for 5 years in an effort to survive in this ecosystem, so I can't actually afford much more myself.

*Source note:* captured on 2026-12-20 through a public mirror of X's post data (FxTwitter), because x.com cannot be fetched without logging in. The same text appears unchanged in a third party's quote-post. Typos are reproduced as written.

## Clarifications Pi has posted since

| Date (UTC) | Clarification | Source |
|---|---|---|
| 2026-03-14 | Offers to clarify any criterion in good faith up front. | [post](https://x.com/Quantumplation/status/2032640086005653636) |
| 2026-03-14 | If several people claim, Pi's own $5k goes to the **first** successful claimant; his treasury-funding advocacy is open to all of them. | [post](https://x.com/Quantumplation/status/2032682105965035551) |
| 2026-03-14 | Each project is evaluated **once**. | [post](https://x.com/Quantumplation/status/2032731357017784545) |
| 2026-03-14 | Miniprotocol scope tracks the Haskell node: if the Haskell team ships Leios before you claim, you must implement those protocols too. | [post](https://x.com/Quantumplation/status/2032764746051568039) |
| 2026-03-14 | "Soft" qualities (readable code, spec clarity) are not criteria. | [post](https://x.com/Quantumplation/status/2032771880747200704) |
| 2026-03-14 | Pot raised through community matching offers. | [post](https://x.com/Quantumplation/status/2032851585408155932) |
| 2026-03-19 | About this project specifically: Pi will pay out if Elder meets the goal, and may pay for his time anyway if he comes close, provided the knowledge base and artifacts are open source. | [post](https://x.com/Quantumplation/status/2034700931942769024) |
| 2026-05-14 | **How to claim:** email Pi's first name at sundae.fi with subject "Vibe-node bounty claim" and a link to the git repository. | [post](https://x.com/Quantumplation/status/2055051989659038174) |
| 2026-05-15 | Include instructions for running a **private testnet with 2 Haskell nodes plus your node**, and make sure it actually connects to them. | [post](https://x.com/Quantumplation/status/2055121276646154294) |
| 2026-05-17 | Evaluation is pinned to an **exact commit hash**. | [post](https://x.com/Quantumplation/status/2056026622508011956) |
| 2026-05-18 | First official evaluation: the first entry evaluated **failed** and is disqualified from all future submissions. | [post](https://x.com/Quantumplation/status/2056426975850365346), [write-up](https://www.314pool.com/post/dugite-bounty) |

## Current rules (as of 2026-12-20)

- **Prize:** a **$20k** pool ("unless I missed someone!", per Pi's 2026-05-18 write-up), plus his campaign for retroactive treasury funding. Pi's own $5k goes only to the first successful claimant.
- **Deadline:** before the alternative node efforts named in the challenge text claim mainnet readiness, or one year from 2026-03-14, **whichever is later**, so no earlier than about **2027-03-14**.
- **One shot:** each person gets **one** submission. A failed evaluation disqualifies the entry permanently.
- **Evaluation:** after a claim, a 1-month grace period, then 5 days of testing against a pinned commit.
- **Pass/fail test** (from the write-up): Pi must be unable to find any of
    - a transaction accepted by the alternate node and rejected by the Haskell node, or vice versa;
    - a block accepted or forged by the alternate node and rejected by the Haskell node, or vice versa;
    - a sequence of blocks after which the two nodes disagree on the consensus tip.
- **How the first evaluated entry failed:** Pi shortened a vkey witness signature by one byte. The entry accepted the transaction over N2C tx-submission and forged a block containing it, and the Haskell nodes rejected that block. Pi reports finding "many more" wire-format and ledger-state deviations, which he is keeping private for future evaluations.

## Acceptance criteria, in our words

The node must:

1. **Sync** from a recent mainnet Mithril snapshot or genesis to tip.
2. **Produce valid blocks** accepted by other nodes on preview or preprod.
3. **Implement every node-to-node miniprotocol the Haskell node implements at claim time**: handshake, chain-sync, block-fetch, tx-submission, keep-alive, peer-sharing, and anything new such as Leios.
4. **Implement every node-to-client miniprotocol the Haskell node implements at claim time**: handshake, local chain-sync, local tx-submission, local state-query, local tx-monitor, at the N2C versions the current Haskell node speaks.
5. **Run in a private testnet** alongside 2 Haskell nodes, with run instructions.
6. **Match or beat** the Haskell node's average memory usage across 10 days.
7. **Agree on tip selection** within 2160 slots for 10 continuous days.
8. **Recover from power loss** at any time without human intervention.
9. **Agree with the Haskell node** on every transaction's validity, every block's validity, and chain-tip selection, including adversarial, malformed, and boundary inputs.

## Our stricter rule: Haskell is the only reference

Pi's rules require "from scratch" and low structural similarity to alternative nodes. **We go further:** we do not reference, use, or take influence from *any* alternative Cardano node implementation (Amaru, Dingo, Dolos, Dugite, or any other). The only permitted sources are:

1. the published specifications (formal ledger specs, CIPs, Ouroboros papers, CDDL);
2. the Haskell `cardano-node` and its ecosystem (`cardano-ledger`, `ouroboros-network`, `ouroboros-consensus`, `plutus`).

Because the pass/fail test is *disagreement with the Haskell node*, the Haskell node is the oracle. We mirror its behaviour and its internal structures (chain storage, chain selection, ledger-state handling, protocol state machines) as closely as Python allows, even where we use different technologies underneath.

## Why Python?

No existing alternative Cardano node uses Python, so the MOSS/JPlag similarity concern is moot, and our implementation is original by construction.
