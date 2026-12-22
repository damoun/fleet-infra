#!/bin/sh
# Chromium ignores SSL_CERT_FILE and reads its trust from the NSS database in
# the home directory.
set -eu

ca=/etc/egress-ca/ca.crt
[ -f "$ca" ] || exit 0

db=$HOME/.pki/nssdb
mkdir -p "$db"
[ -f "$db/cert9.db" ] || certutil -d "sql:$db" -N --empty-password
# Replace the entry, so a persistent home follows a rotated CA.
certutil -d "sql:$db" -D -n egress-ca 2>/dev/null || true
certutil -d "sql:$db" -A -n egress-ca -t C,, -i "$ca"
