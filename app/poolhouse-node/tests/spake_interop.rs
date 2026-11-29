//! Join exchanges with messages and keys produced by spake2 0.4.0.
//! The fixed RNG is only for reproducing these public test vectors.
use spake2::{Ed25519Group, Identity, Password, Spake2};
use std::convert::Infallible;

struct VectorRng;
impl spake2::rand_core::TryRng for VectorRng {
    type Error = Infallible;
    fn try_next_u32(&mut self) -> Result<u32, Self::Error> { Ok(0x41414141) }
    fn try_next_u64(&mut self) -> Result<u64, Self::Error> { Ok(0x4141414141414141) }
    fn try_fill_bytes(&mut self, dst: &mut [u8]) -> Result<(), Self::Error> { dst.fill(0x41); Ok(()) }
}
impl spake2::rand_core::TryCryptoRng for VectorRng {}

fn bytes(hex: &str) -> Vec<u8> {
    hex.as_bytes().chunks_exact(2).map(|chunk| {
        u8::from_str_radix(std::str::from_utf8(chunk).unwrap(), 16).unwrap()
    }).collect()
}

#[test]
fn joins_with_previous_spake2_version_in_both_directions() {
    let password = Password::new(b"test join code");
    let a = Identity::new(b"a");
    let b = Identity::new(b"b");
    let (state, msg) = Spake2::<Ed25519Group>::start_a_with_rng(&password, &a, &b, VectorRng);
    assert_eq!(msg, bytes("41530ddbd52d138a1faea974ba4d8e30ebc9cd923c83990a565a8a6efa6606f77f"));
    assert_eq!(state.finish(&bytes("42be39ddc41528edc3d6dd84149905190540f4dc4f1210e21309f6c997fda5110c")).unwrap(),
        bytes("639c282ee614d54d224ed208f50bbd7f3baffe8a39a31a58fdbe56f8ad3f03d3"));
    let (state, msg) = Spake2::<Ed25519Group>::start_b_with_rng(&password, &a, &b, VectorRng);
    assert_eq!(msg, bytes("42bdc577de6e1904e6e282bff0c74bc62319c03defdf591365ec5aa574ce2e4aa4"));
    assert_eq!(state.finish(&bytes("412f77efa626ef4c408f8134963b552619c12e887a9fb1b06ccbf90198f43513cd")).unwrap(),
        bytes("146925ad0861d7c9051c43c180fe238148b8ae3acf83f8dbca942078e6ea7de5"));
}
