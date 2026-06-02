# KES test fixtures

`throwaway.kes.{skey,vkey}` — a **throwaway** Sum6KES key pair generated with
`cardano-cli node key-gen-KES` solely for conformance testing. It was never
registered on any network and controls no value. Committed deliberately so the
KES deserialization/sign/verify path is tested against a *Haskell-generated*
key (the only way to catch seed-expansion divergence — see VNODE-417).
