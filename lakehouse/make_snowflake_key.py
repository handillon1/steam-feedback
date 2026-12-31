"""Make an RSA key pair for Snowflake key-pair sign-in (D28). Run once: python lakehouse/make_snowflake_key.py
The private key goes OUTSIDE the repo (~/.snowflake/); only the public key is printed, to paste into Snowflake."""
from pathlib import Path
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

KEY = Path.home() / ".snowflake" / "steam_rsa_key.p8"

def main():
    if KEY.exists():
        raise SystemExit(f"{KEY} already exists; not overwriting it")
    KEY.parent.mkdir(exist_ok=True)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    KEY.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()))
    pub = key.public_key().public_bytes(serialization.Encoding.PEM,
                                        serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    body = "".join(line for line in pub.splitlines() if "PUBLIC KEY" not in line)
    print(f"private key saved to {KEY}\n\nRun this in Snowflake as ACCOUNTADMIN:\n"
          f"ALTER USER <your_username> SET RSA_PUBLIC_KEY='{body}';")

if __name__ == "__main__":
    main()