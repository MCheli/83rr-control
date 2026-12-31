#!/bin/bash
# Builds timelock/dist/ for the image: the static timelock binary and the official
# gocryptfs v2.7.0 release (gocryptfs + gocryptfs-xray), checked against the release
# asset's sha256. Needs Go from go.mod (CI: actions/setup-go with go-version-file).
set -euo pipefail
cd "$(dirname "$0")"
VERSION=${1:-dev}
GC_URL=https://github.com/rfjakob/gocryptfs/releases/download/v2.7.0/gocryptfs_v2.7.0_linux-static_amd64.tar.gz
GC_SHA256=3e2e2a5270921e01bfbb46ebc39b614d0146d6961a28de4ba9cc5d43534b8dcf
mkdir -p dist
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -ldflags "-s -w -X main.version=${VERSION}" -o dist/timelock .
tmp=$(mktemp -d)
curl -fsSL --retry 3 -o "$tmp/gc.tgz" "$GC_URL"
echo "${GC_SHA256}  $tmp/gc.tgz" | sha256sum -c -
tar -xzf "$tmp/gc.tgz" -C dist gocryptfs gocryptfs-xray
rm -r "$tmp"
dist/gocryptfs -version
