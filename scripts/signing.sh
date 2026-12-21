#!/bin/zsh
# Prints the code-signing identity Righthand.app should be signed with on this Mac, creating one if there is none.
#
# Why it matters: macOS remembers the permissions you give Righthand (Accessibility, Screen Recording, Microphone,
# control of other apps) for the certificate the app is signed with. Signed with the same certificate every time,
# the app keeps them when it is rebuilt or updated. Unsigned ("ad-hoc") it would ask for all of them again after
# every update.
#
# Order: RIGHTHAND_SIGN_IDENTITY if set; else a Developer ID or Apple Development certificate if you have one; else a
# certificate made here for this purpose ("Righthand Local Signing"), kept in a keychain of its own
# (~/Library/Keychains/righthand-signing.keychain-db) so nothing in your login keychain is touched. That certificate
# is only good for this Mac: an app signed with it will not open on someone else's.
set -euo pipefail

if [[ -n "${RIGHTHAND_SIGN_IDENTITY:-}" ]]; then
  print -r -- "$RIGHTHAND_SIGN_IDENTITY"; exit 0
fi
id=$(security find-identity -v -p codesigning 2>/dev/null | awk '/Developer ID Application|Apple Development/{print $2; exit}')
if [[ -n "$id" ]]; then
  print -r -- "$id"; exit 0
fi

NAME="Righthand Local Signing"
KC="$HOME/Library/Keychains/righthand-signing.keychain-db"
PW_FILE="$HOME/.config/righthand/signing-keychain-password"
mkdir -p "$HOME/.config/righthand"
if [[ ! -f "$KC" || ! -f "$PW_FILE" ]]; then
  rm -f "$KC"
  umask 077
  /usr/bin/openssl rand -hex 24 > "$PW_FILE"
  PW=$(cat "$PW_FILE")
  tmp=$(mktemp -d)
  cat > "$tmp/cert.cnf" <<EOF
[req]
distinguished_name = dn
x509_extensions = ext
prompt = no
[dn]
CN = $NAME
[ext]
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature
extendedKeyUsage = critical,codeSigning
EOF
  /usr/bin/openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -keyout "$tmp/key.pem" -out "$tmp/cert.pem" -config "$tmp/cert.cnf" >/dev/null 2>&1
  /usr/bin/openssl pkcs12 -export -inkey "$tmp/key.pem" -in "$tmp/cert.pem" -out "$tmp/id.p12" -passout pass:righthand -name "$NAME" >/dev/null 2>&1
  security create-keychain -p "$PW" "$KC" >&2
  security set-keychain-settings "$KC" >&2   # no auto-lock
  security unlock-keychain -p "$PW" "$KC" >&2
  security import "$tmp/id.p12" -k "$KC" -P righthand -T /usr/bin/codesign >/dev/null 2>&1
  security set-key-partition-list -S apple-tool:,apple: -s -k "$PW" "$KC" >/dev/null 2>&1
  rm -rf "$tmp"
  print -u2 "Made a signing certificate for this Mac: \"$NAME\" (in $KC)."
fi
security unlock-keychain -p "$(cat "$PW_FILE")" "$KC" >&2
# codesign is told which keychain to look in: "<name>@<keychain>"
print -r -- "$NAME@$KC"
