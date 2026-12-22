#!/bin/sh
# Publishes a copy of every non-blank pub/<name>.html at <token>/<name>.html and
# writes its link to pub/<name>.url. The writer controls everything under NOTES;
# the name-to-token map lives in STATE, which it cannot reach.
# No -e: one bad file must not stop the others.
set -u
umask 022
export LC_ALL=C
: "${NOTES:=/notes}" "${OUT:=/out}" "${STATE:=/state}" "${PUBLIC_BASE_URL:=}"
: "${INTERVAL:=5}" "${SETTLE:=5}"
base=${PUBLIC_BASE_URL%/}

valid_name() {
    case $1 in '' | [!A-Za-z0-9]* | *[!A-Za-z0-9_-]*) return 1 ;; esac
    [ "${#1}" -le 64 ]
}

valid_token() {
    case $1 in *[!0-9a-f]*) return 1 ;; esac
    [ "${#1}" -eq 32 ]
}

regular() { [ -f "$1" ] && [ ! -L "$1" ]; }

blank() { ! grep -q '[^[:space:]]' "$1"; }

# The writer rewrites files in place, so a file just modified may be half
# written. Test this after reading the content, never before.
settled() { [ $(($(date +%s) - $(stat -c %Y "$1"))) -ge "$SETTLE" ]; }

token_of() { cat "$STATE/$1" 2>/dev/null; }

unpublish() {
    token=$(token_of "$1")
    if valid_token "$token"; then rm -rf "${OUT:?}/${token:?}" 2>/dev/null; fi
    rm -f "${STATE:?}/${1:?}"
}

publish() {
    src=$NOTES/pub/$1.html
    token=$(token_of "$1")
    if valid_token "$token" && cmp -s "$src" "$OUT/$token/$1.html"; then return 0; fi
    settled "$src" || return 0
    if ! valid_token "$token"; then
        token=$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')
        valid_token "$token" || return 1
        echo "$token" >"$STATE/.new" && sync && mv -f "$STATE/.new" "$STATE/$1" || return 1
    fi
    dir=$OUT/$token
    mkdir -p "$dir" || return 1
    rm -f "${dir:?}/.new"
    # -P copies a symlink as a symlink, so one swapped in is never followed.
    cp -P "$src" "$dir/.new" || return 1
    if regular "$dir/.new" && settled "$src"; then
        mv -f "$dir/.new" "$dir/$1.html"
    else
        rm -f "${dir:?}/.new"
    fi
}

remove_url() {
    url=$NOTES/pub/$1.url
    if [ -L "$url" ] || [ -f "$url" ]; then rm -f "${url:?}"; fi
}

link() {
    token=$(token_of "$1")
    if [ -z "$base" ]; then
        remove_url "$1"
        return
    fi
    valid_token "$token" && [ -f "$OUT/$token/$1.html" ] || return 0
    url=$NOTES/pub/$1.url
    want=$base/$token/$1.html
    if regular "$url" && echo "$want" | cmp -s - "$url"; then return 0; fi
    tmp=$(mktemp "$NOTES/pub/.url.XXXXXX") || return 1
    echo "$want" >"$tmp" && chmod 0644 "$tmp" && mv -fT "$tmp" "$url" && return 0
    rm -f "${tmp:?}"
    return 1
}

sync_pages() {
    for entry in "$STATE"/*; do
        [ -f "$entry" ] || continue
        name=${entry##*/}
        src=$NOTES/pub/$name.html
        if ! regular "$src" || { blank "$src" && settled "$src"; }; then
            unpublish "$name"
        fi
    done
    for src in "$NOTES"/pub/*.html; do
        name=${src##*/}
        name=${name%.html}
        valid_name "$name" && regular "$src" || continue
        # Errors would put the token in the pod log.
        if ! blank "$src"; then
            publish "$name" 2>/dev/null || echo "pages: publish failed" >&2
        fi
        link "$name" 2>/dev/null || echo "pages: link failed" >&2
    done
    # Copies no name maps to, and links with no published page.
    for dir in "$OUT"/*; do
        [ -e "$dir" ] || continue
        orphan=${dir##*/}
        grep -qxF "$orphan" "$STATE"/* 2>/dev/null || rm -rf "${OUT:?}/${orphan:?}" 2>/dev/null
    done
    for url in "$NOTES"/pub/*.url; do
        name=${url##*/}
        name=${name%.url}
        if valid_name "$name" && [ ! -e "$STATE/$name" ]; then remove_url "$name"; fi
    done
}

# PID 1 ignores TERM unless trapped; waiting on a background sleep lets it run.
trap 'exit 0' TERM INT
while :; do
    sync_pages
    sleep "$INTERVAL" &
    wait $!
done
