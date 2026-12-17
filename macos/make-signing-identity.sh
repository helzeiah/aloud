#!/bin/bash
# One-time: create a self-signed code-signing identity for local builds.
#
# It lives in its own keychain under ~/.config/aloud/signing (never added to
# the keychain search list), so it touches nothing else. Why it exists: TCC
# ties the Accessibility grant to the app's designated requirement. Ad-hoc
# signing pins that to the exact binary hash, so every rebuild would lose the
# grant; a stable certificate keeps it.
set -euo pipefail

DIR="$HOME/.config/aloud/signing"
KEYCHAIN="$DIR/aloud-signing.keychain-db"
NAME="aloud Local Code Signing"

if [ -f "$KEYCHAIN" ]; then
  echo "Already exists: $KEYCHAIN"
  exit 0
fi

mkdir -p "$DIR"
chmod 700 "$DIR"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

cat > "$TMP/cert.cnf" <<EOF
[req]
distinguished_name = dn
x509_extensions = ext
prompt = no
[dn]
CN = $NAME
[ext]
basicConstraints = critical,CA:false
keyUsage = critical,digitalSignature
extendedKeyUsage = critical,codeSigning
EOF

openssl req -x509 -newkey rsa:2048 -nodes -days 7300 -config "$TMP/cert.cnf" \
  -keyout "$TMP/key.pem" -out "$TMP/cert.pem" 2>/dev/null
openssl pkcs12 -export -legacy -inkey "$TMP/key.pem" -in "$TMP/cert.pem" \
  -name "$NAME" -out "$TMP/id.p12" -passout pass:aloud

PASS="$(openssl rand -hex 16)"
printf '%s' "$PASS" > "$DIR/keychain.pass"
chmod 600 "$DIR/keychain.pass"

security create-keychain -p "$PASS" "$KEYCHAIN"
security set-keychain-settings "$KEYCHAIN"
security unlock-keychain -p "$PASS" "$KEYCHAIN"
security import "$TMP/id.p12" -k "$KEYCHAIN" -P aloud -T /usr/bin/codesign -A >/dev/null
security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$PASS" "$KEYCHAIN" >/dev/null
echo "Created $NAME in $KEYCHAIN"
