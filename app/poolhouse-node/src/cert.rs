//! The device certificate: self-signed, made from the device key with fixed dates and a serial from the public key, so
//! the SHA-256 of its DER is the device's identity for as long as the key exists, however often the file is made again.
//!
//! The certificate is the device key in an X.509 wrapper (Ed25519), so the board fingerprint
//! (hash of the public key) can always be read back out of a certificate a peer showed.

use std::path::Path;

use ed25519_dalek::pkcs8::EncodePrivateKey;
use ed25519_dalek::SigningKey;
use rcgen::{date_time_ymd, CertificateParams, DistinguishedName, DnType, KeyPair, SerialNumber, PKCS_ED25519};
use rustls::pki_types::{CertificateDer, PrivateKeyDer, PrivatePkcs8KeyDer};
use x509_parser::prelude::{FromDer, X509Certificate};

use crate::error::{Error, Result};
use crate::fsutil::{sha256_hex, write_atomic};

pub const FILE: &str = "device.cert";

/// The fingerprint of a certificate: SHA-256 of its DER, as lower-case hex.
pub fn cert_fingerprint(der: &[u8]) -> String {
    sha256_hex(der)
}

/// Whether ``text`` is a fingerprint: 64 lower-case hex digits.
pub fn valid_fingerprint(text: &str) -> bool {
    text.len() == 64 && text.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

/// The first twenty-four characters of a fingerprint in groups of four, as a person compares them across two screens: 96 bits, so no
/// key can be ground to look like another.
pub fn words(fingerprint: &str) -> String {
    fingerprint.as_bytes().chunks(4).take(6).map(|c| String::from_utf8_lossy(c).into_owned()).collect::<Vec<_>>().join(" ")
}

/// Whether ``der`` is a well-formed certificate.
pub fn parses(der: &[u8]) -> bool {
    X509Certificate::from_der(der).is_ok_and(|(rest, _)| rest.is_empty())
}

/// The Ed25519 public key of the device whose certificate this is.
pub fn device_public(der: &[u8]) -> Result<[u8; 32]> {
    let (_, cert) = X509Certificate::from_der(der).map_err(|_| Error::Invalid("not a certificate".into()))?;
    <[u8; 32]>::try_from(cert.tbs_certificate.subject_pki.subject_public_key.data.as_ref()).map_err(|_| Error::Invalid("a device certificate holds an Ed25519 key".into()))
}

/// The board fingerprint (hash of the Ed25519 public key) of the device whose certificate this is.
pub fn board_fingerprint(der: &[u8]) -> Result<String> {
    device_public(der).map(|key| sha256_hex(&key))
}

/// A device's certificate and the key it signs with.
#[derive(Clone)]
pub struct Identity {
    pub der: Vec<u8>,
    pkcs8: Vec<u8>,
}

impl Identity {
    pub fn fingerprint(&self) -> String {
        cert_fingerprint(&self.der)
    }

    pub fn chain(&self) -> Vec<CertificateDer<'static>> {
        vec![CertificateDer::from(self.der.clone())]
    }

    pub fn private_key(&self) -> PrivateKeyDer<'static> {
        PrivateKeyDer::from(PrivatePkcs8KeyDer::from(self.pkcs8.clone()))
    }
}

/// The calendar date of a day count since 1970-01-01 (proleptic Gregorian).
pub(crate) fn civil(days: i64) -> (i32, u8, u8) {
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u8;
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u8;
    ((yoe + era * 400 + i64::from(m <= 2)) as i32, m, d)
}

fn pkcs8_of(key: &SigningKey) -> Result<Vec<u8>> {
    key.to_pkcs8_der().map(|d| d.as_bytes().to_vec()).map_err(|e| Error::Invalid(format!("device key: {e}")))
}

fn make(key: &SigningKey, pkcs8: &[u8]) -> Result<Vec<u8>> {
    let pair = KeyPair::from_pkcs8_der_and_sign_algo(&PrivatePkcs8KeyDer::from(pkcs8.to_vec()), &PKCS_ED25519)
        .map_err(|e| Error::Invalid(format!("device key: {e}")))?;
    let mut params = CertificateParams::new(Vec::<String>::new()).map_err(|e| Error::Invalid(e.to_string()))?;
    let mut name = DistinguishedName::new();
    name.push(DnType::CommonName, "poolhouse-node");
    params.distinguished_name = name;
    // The certificate is a function of the key alone: fixed dates and a serial taken from the public key, so the same key makes the
    // same certificate every time. Peers pin the certificate's fingerprint, so one made again (the file lost, a state directory
    // rebuilt) must not become a stranger to a pool that knows the device.
    params.not_before = date_time_ymd(2026, 1, 1);
    params.not_after = date_time_ymd(2126, 1, 1);
    params.serial_number = Some(SerialNumber::from_slice(&key.verifying_key().as_bytes()[..16]));
    let cert = params.self_signed(&pair).map_err(|e| Error::Invalid(format!("certificate: {e}")))?;
    debug_assert!(board_fingerprint(cert.der()).is_ok_and(|f| f == crate::device::fingerprint(key)));
    Ok(cert.der().to_vec())
}

/// Load the certificate of ``key`` from ``dir``, making it on first use. A stored certificate
/// that is not this key's is replaced (it is a new identity).
pub fn load_or_create(dir: &Path, key: &SigningKey) -> Result<Identity> {
    let pkcs8 = pkcs8_of(key)?;
    let path = dir.join(FILE);
    if let Ok(der) = std::fs::read(&path) {
        if board_fingerprint(&der).is_ok_and(|f| f == crate::device::fingerprint(key)) {
            return Ok(Identity { der, pkcs8 });
        }
    }
    let der = make(key, &pkcs8)?;
    write_atomic(&path, &der)?;
    Ok(Identity { der, pkcs8 })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Pinned, so anything that changes the bytes (a date from the clock, another encoding in the certificate library) fails here:
    /// it would give every remade certificate a new identity.
    #[test]
    fn the_certificate_of_a_key_is_always_the_same_bytes() {
        let key = SigningKey::from_bytes(&[7; 32]);
        let der = make(&key, &pkcs8_of(&key).unwrap()).unwrap();
        assert_eq!(cert_fingerprint(&der), "16cc60f0d6e9f3a7971e6d86366c78b3ab60afa6960846144d0c7d0ddbab54f5");
    }

    #[test]
    fn a_lost_certificate_file_comes_back_as_the_same_identity() {
        let held = tempfile::tempdir().unwrap();
        let dir = held.path().to_path_buf();
        let key = SigningKey::from_bytes(&[9; 32]);
        let before = load_or_create(&dir, &key).unwrap().fingerprint();
        std::fs::remove_file(dir.join(FILE)).unwrap();
        assert_eq!(load_or_create(&dir, &key).unwrap().fingerprint(), before);
        let other = load_or_create(&dir, &SigningKey::from_bytes(&[10; 32])).unwrap().fingerprint();
        assert_ne!(other, before);
    }
}
