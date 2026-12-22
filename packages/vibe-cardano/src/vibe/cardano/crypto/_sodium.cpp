/**
 * _sodium — pybind11 bindings to the Praos VRF of the libsodium cardano-node
 * 11.2.4 links.
 *
 * The library is built from vendor/libsodium-iog, pinned to the commit
 * cardano-node 11.2.4 pins (input-output-hk/libsodium @ dbb48cce, from
 * cardano-node's flake.lock). Only the VRF is bound here: it exists only in
 * IOG's fork, so no packaged library provides it. Ed25519 (DSIGN and the KES
 * leaves) goes through PyNaCl's bundled upstream libsodium instead; see
 * vibe/cardano/crypto/dsign.py and tests/crypto/test_ed25519_differential.py.
 *
 * VRF (Cardano.Crypto.VRF.Praos, cardano-crypto-praos): the IOG fork's
 * ECVRF-ED25519-SHA512-Elligator2 (draft-irtf-cfrg-vrf-03), bound through the
 * same crypto_vrf_ietfdraft03_* symbols Haskell imports (Praos.hs:172-199).
 */

#include <pybind11/pybind11.h>
#include <sodium.h>

#include <string>
#include <string_view>

namespace py = pybind11;

namespace {

// ---------------------------------------------------------------------------
// Sizes (from the pinned libsodium headers)
// ---------------------------------------------------------------------------

constexpr size_t VRF_PROOF_SIZE = crypto_vrf_ietfdraft03_BYTES;           // 80
constexpr size_t VRF_OUTPUT_SIZE = crypto_vrf_ietfdraft03_OUTPUTBYTES;    // 64
constexpr size_t VRF_PK_SIZE = crypto_vrf_ietfdraft03_PUBLICKEYBYTES;     // 32
constexpr size_t VRF_SK_SIZE = crypto_vrf_ietfdraft03_SECRETKEYBYTES;     // 64
constexpr size_t VRF_SEED_SIZE = crypto_vrf_ietfdraft03_SEEDBYTES;        // 32

const unsigned char* uc(std::string_view s) {
    return reinterpret_cast<const unsigned char*>(s.data());
}

py::bytes to_bytes(const unsigned char* p, size_t n) {
    return py::bytes(reinterpret_cast<const char*>(p), n);
}

void require_size(std::string_view value, size_t expected, const char* what) {
    if (value.size() != expected) {
        throw py::value_error(
            std::string(what) + " must be " + std::to_string(expected) + " bytes, got " +
            std::to_string(value.size()));
    }
}

// ---------------------------------------------------------------------------
// VRF (Cardano.Crypto.VRF.Praos, ietfdraft03)
// ---------------------------------------------------------------------------

py::tuple vrf_keypair_from_seed(py::bytes seed) {
    std::string_view s = seed;
    require_size(s, VRF_SEED_SIZE, "VRF seed");
    unsigned char pk[VRF_PK_SIZE];
    unsigned char sk[VRF_SK_SIZE];
    if (crypto_vrf_ietfdraft03_keypair_from_seed(pk, sk, uc(s)) != 0) {
        throw std::runtime_error("crypto_vrf_ietfdraft03_keypair_from_seed failed");
    }
    py::tuple out = py::make_tuple(to_bytes(pk, sizeof pk), to_bytes(sk, sizeof sk));
    sodium_memzero(sk, sizeof sk);
    return out;
}

py::tuple vrf_keypair() {
    unsigned char seed[VRF_SEED_SIZE];
    randombytes_buf(seed, sizeof seed);
    py::bytes seed_bytes = to_bytes(seed, sizeof seed);
    sodium_memzero(seed, sizeof seed);
    return vrf_keypair_from_seed(seed_bytes);
}

py::bytes vrf_prove(py::bytes sk, py::bytes alpha) {
    std::string_view k = sk;
    std::string_view a = alpha;
    require_size(k, VRF_SK_SIZE, "VRF secret key");
    unsigned char proof[VRF_PROOF_SIZE];
    if (crypto_vrf_ietfdraft03_prove(proof, uc(k), uc(a), a.size()) != 0) {
        throw std::runtime_error("crypto_vrf_ietfdraft03_prove failed");
    }
    return to_bytes(proof, sizeof proof);
}

// Returns the 64-byte output, or None when the proof does not verify.
py::object vrf_verify(py::bytes pk, py::bytes proof, py::bytes alpha) {
    std::string_view k = pk;
    std::string_view p = proof;
    std::string_view a = alpha;
    require_size(k, VRF_PK_SIZE, "VRF public key");
    require_size(p, VRF_PROOF_SIZE, "VRF proof");
    unsigned char output[VRF_OUTPUT_SIZE];
    int rc;
    {
        py::gil_scoped_release release;
        rc = crypto_vrf_ietfdraft03_verify(output, uc(k), uc(p), uc(a), a.size());
    }
    if (rc != 0) {
        return py::none();
    }
    return to_bytes(output, sizeof output);
}

// Returns the 64-byte output, or None when the proof does not decode
// (Haskell's outputFromProof returns Nothing, Praos.hs:514-522).
py::object vrf_proof_to_hash(py::bytes proof) {
    std::string_view p = proof;
    require_size(p, VRF_PROOF_SIZE, "VRF proof");
    unsigned char output[VRF_OUTPUT_SIZE];
    if (crypto_vrf_ietfdraft03_proof_to_hash(output, uc(p)) != 0) {
        return py::none();
    }
    return to_bytes(output, sizeof output);
}

}  // namespace

PYBIND11_MODULE(_sodium, m) {
    m.doc() = "Praos VRF (ietfdraft03) from the libsodium cardano-node 11.2.4 pins.";

    // sodium_init is idempotent and thread-safe; a failure is an import error
    // (the extension is mandatory, so the node cannot start without it).
    if (sodium_init() < 0) {
        throw py::import_error("sodium_init() failed");
    }

    m.attr("VRF_PROOF_SIZE") = VRF_PROOF_SIZE;
    m.attr("VRF_OUTPUT_SIZE") = VRF_OUTPUT_SIZE;
    m.attr("VRF_PK_SIZE") = VRF_PK_SIZE;
    m.attr("VRF_SK_SIZE") = VRF_SK_SIZE;
    m.attr("VRF_SEED_SIZE") = VRF_SEED_SIZE;
    m.attr("SODIUM_VERSION") = sodium_version_string();

    m.def("vrf_keypair_from_seed", &vrf_keypair_from_seed, py::arg("seed"),
          "(pk 32, sk 64) from a 32-byte seed (crypto_vrf_ietfdraft03_keypair_from_seed).");
    m.def("vrf_keypair", &vrf_keypair, "(pk 32, sk 64) from a random seed.");
    m.def("vrf_prove", &vrf_prove, py::arg("sk"), py::arg("alpha"),
          "80-byte proof (crypto_vrf_ietfdraft03_prove).");
    m.def("vrf_verify", &vrf_verify, py::arg("pk"), py::arg("proof"), py::arg("alpha"),
          "64-byte output, or None if the proof does not verify.");
    m.def("vrf_proof_to_hash", &vrf_proof_to_hash, py::arg("proof"),
          "64-byte output of a proof, or None if it does not decode (no verification).");
}
