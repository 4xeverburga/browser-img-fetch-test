"""Create a local CA and a cdn.test certificate in out/certs, and print the SPKI hash
that Chrome needs for --ignore-certificate-errors-spki-list."""
import subprocess

import config as C


def sh(cmd: str) -> str:
    return subprocess.run(cmd, shell=True, check=True, capture_output=True, text=True, cwd=C.CERTS_DIR).stdout


def spki_hash() -> str:
    return sh(
        "openssl x509 -in cdn.crt -pubkey -noout | openssl pkey -pubin -outform der"
        " | openssl dgst -sha256 -binary | openssl base64 -A"
    ).strip()


def main() -> None:
    C.CERTS_DIR.mkdir(parents=True, exist_ok=True)
    if not (C.CERTS_DIR / "cdn.crt").exists():
        sh("openssl ecparam -name prime256v1 -genkey -noout -out ca.key")
        # proper CA extensions: Python 3.13+ verifies strictly (VERIFY_X509_STRICT)
        sh('openssl req -x509 -new -key ca.key -sha256 -days 3650 -subj "/CN=img-fetch-test CA"'
           ' -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign"'
           ' -addext "subjectKeyIdentifier=hash" -out ca.crt')
        sh("openssl ecparam -name prime256v1 -genkey -noout -out cdn.key")
        sh(f'openssl req -new -key cdn.key -subj "/CN={C.CDN_HOST}" -out cdn.csr')
        (C.CERTS_DIR / "ext.cnf").write_text(
            f"subjectAltName=DNS:{C.CDN_HOST}\nextendedKeyUsage=serverAuth\nbasicConstraints=critical,CA:FALSE\n"
            "keyUsage=critical,digitalSignature\nauthorityKeyIdentifier=keyid\nsubjectKeyIdentifier=hash\n"
        )
        sh("openssl x509 -req -in cdn.csr -CA ca.crt -CAkey ca.key -CAcreateserial -days 365 -sha256 -extfile ext.cnf -out cdn.crt")
        sh("cat cdn.crt ca.crt > cdn.fullchain.crt")
    (C.CERTS_DIR / "spki.txt").write_text(spki_hash())
    print("SPKI:", spki_hash())


if __name__ == "__main__":
    main()
