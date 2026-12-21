/**
 * _sodium — pybind11 bindings to the libsodium that cardano-node 11.2.4 links.
 *
 * The library is built from vendor/libsodium-iog, pinned to the commit
 * cardano-node 11.2.4 pins (input-output-hk/libsodium @ dbb48cce, from
 * cardano-node's flake.lock). This is the only Ed25519 and VRF backend in
 * vibe-node, so every signature verdict is the verdict Haskell gets.
 *
 * Ed25519 (Cardano.Crypto.DSIGN.Ed25519, cardano-crypto-class):
 *   - genKeyDSIGN          -> crypto_sign_ed25519_seed_keypair  (Ed25519.hs:215-224)
 *   - deriveVerKeyDSIGN    -> crypto_sign_ed25519_sk_to_pk      (Ed25519.hs:171-177)
 *   - signDSIGN            -> crypto_sign_ed25519_detached      (Ed25519.hs:185-196)
 *   - verifyDSIGN          -> crypto_sign_ed25519_verify_detached (Ed25519.hs:198-210)
 *   The library is built without ED25519_COMPAT, so verification rejects a
 *   non-canonical S (S >= L), a small-order R and a non-canonical or
 *   small-order public key (src/libsodium/crypto_sign/ed25519/ref10/open.c).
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

constexpr size_t ED25519_SEED_SIZE = crypto_sign_ed25519_SEEDBYTES;       // 32
constexpr size_t ED25519_PK_SIZE = crypto_sign_ed25519_PUBLICKEYBYTES;    // 32
constexpr size_t ED25519_SK_SIZE = crypto_sign_ed25519_SECRETKEYBYTES;    // 64
constexpr size_t ED25519_SIG_SIZE = crypto_sign_ed25519_BYTES;            // 64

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

// Expand a 32-byte seed into libsodium's 64-byte secret key (seed || pk),
// as Haskell's genKeyDSIGN does for every Ed25519 sign key it holds.
struct Ed25519SecretKey {
    unsigned char pk[ED25519_PK_SIZE];
    unsigned char sk[ED25519_SK_SIZE];

    explicit Ed25519SecretKey(std::string_view seed) {
        require_size(seed, ED25519_SEED_SIZE, "Ed25519 seed");
        if (crypto_sign_ed25519_seed_keypair(pk, sk, uc(seed)) != 0) {
            throw std::runtime_error("crypto_sign_ed25519_seed_keypair failed");
        }
    }
    ~Ed25519SecretKey() {
        sodium_memzero(sk, sizeof sk);
    }
    Ed25519SecretKey(const Ed25519SecretKey&) = delete;
    Ed25519SecretKey& operator=(const Ed25519SecretKey&) = delete;
};

// ---------------------------------------------------------------------------
// Ed25519 (Cardano.Crypto.DSIGN.Ed25519)
// ---------------------------------------------------------------------------

py::bytes ed25519_derive_vk(py::bytes seed) {
    Ed25519SecretKey key(seed);
    unsigned char vk[ED25519_PK_SIZE];
    if (crypto_sign_ed25519_sk_to_pk(vk, key.sk) != 0) {
        throw std::runtime_error("crypto_sign_ed25519_sk_to_pk failed");
    }
    return to_bytes(vk, sizeof vk);
}

py::bytes ed25519_sign(py::bytes seed, py::bytes msg) {
    Ed25519SecretKey key(seed);
    std::string_view m = msg;
    unsigned char sig[ED25519_SIG_SIZE];
    int rc;
    {
        py::gil_scoped_release release;
        rc = crypto_sign_ed25519_detached(sig, nullptr, uc(m), m.size(), key.sk);
    }
    if (rc != 0) {
        throw std::runtime_error("crypto_sign_ed25519_detached failed");
    }
    return to_bytes(sig, sizeof sig);
}

bool ed25519_verify(py::bytes vk, py::bytes msg, py::bytes sig) {
    std::string_view v = vk;
    std::string_view m = msg;
    std::string_view s = sig;
    require_size(v, ED25519_PK_SIZE, "Ed25519 verification key");
    require_size(s, ED25519_SIG_SIZE, "Ed25519 signature");
    int rc;
    {
        py::gil_scoped_release release;
        rc = crypto_sign_ed25519_verify_detached(uc(s), uc(m), m.size(), uc(v));
    }
    return rc == 0;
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
    m.doc() = "Ed25519 DSIGN and Praos VRF from the libsodium cardano-node 11.2.4 pins.";

    // sodium_init is idempotent and thread-safe; a failure is an import error
    // (the extension is mandatory, so the node cannot start without it).
    if (sodium_init() < 0) {
        throw py::import_error("sodium_init() failed");
    }

    m.attr("ED25519_SEED_SIZE") = ED25519_SEED_SIZE;
    m.attr("ED25519_PK_SIZE") = ED25519_PK_SIZE;
    m.attr("ED25519_SIG_SIZE") = ED25519_SIG_SIZE;
    m.attr("VRF_PROOF_SIZE") = VRF_PROOF_SIZE;
    m.attr("VRF_OUTPUT_SIZE") = VRF_OUTPUT_SIZE;
    m.attr("VRF_PK_SIZE") = VRF_PK_SIZE;
    m.attr("VRF_SK_SIZE") = VRF_SK_SIZE;
    m.attr("VRF_SEED_SIZE") = VRF_SEED_SIZE;
    m.attr("SODIUM_VERSION") = sodium_version_string();

    m.def("ed25519_derive_vk", &ed25519_derive_vk, py::arg("seed"),
          "Verification key of a 32-byte seed (seed_keypair, then sk_to_pk).");
    m.def("ed25519_sign", &ed25519_sign, py::arg("seed"), py::arg("msg"),
          "64-byte detached signature (crypto_sign_ed25519_detached).");
    m.def("ed25519_verify", &ed25519_verify, py::arg("vk"), py::arg("msg"), py::arg("sig"),
          "crypto_sign_ed25519_verify_detached(sig, msg, vk) == 0.");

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
