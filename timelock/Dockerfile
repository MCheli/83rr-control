# syntax=docker/dockerfile:1.7
# timelock: the Go service plus gocryptfs, on distroless static (no shell, no libc).
# Versions checked at the source on 2026-12-31: Go 1.27.5 (go.dev/dl tarball, CGO off), gocryptfs v2.7.0
# (GitHub release asset digest), base digests from the registries. Bump them together.

# Build stage: the repo's existing python slim base (same digest as ../Dockerfile, so no new
# base image) plus the official Go release tarball, checked against go.dev's sha256.
FROM python:3.11.18-slim@sha256:d53230baf257e695b3d3096b8bfe47bb24ebde171eb74b9d3c5164cf017849cf AS build
ADD --checksum=sha256:174b28eaedab04ef98bf14ee72d24122d14f66fcde618c76028b61d9f88fff91 \
    https://go.dev/dl/go1.27.5.linux-amd64.tar.gz /tmp/go.tgz
RUN tar -xzf /tmp/go.tgz -C /usr/local && rm /tmp/go.tgz
ENV PATH=/usr/local/go/bin:$PATH GOTOOLCHAIN=local
ARG VERSION=dev
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download && go mod verify
COPY *.go ./
RUN CGO_ENABLED=0 go build -trimpath -ldflags "-s -w -X main.version=${VERSION}" -o /out/timelock .
# The official static release of gocryptfs, checked against the release asset's sha256.
ADD --checksum=sha256:3e2e2a5270921e01bfbb46ebc39b614d0146d6961a28de4ba9cc5d43534b8dcf \
    https://github.com/rfjakob/gocryptfs/releases/download/v2.7.0/gocryptfs_v2.7.0_linux-static_amd64.tar.gz /tmp/gocryptfs.tgz
RUN tar -xzf /tmp/gocryptfs.tgz -C /out gocryptfs gocryptfs-xray && /out/gocryptfs -version

FROM gcr.io/distroless/static-debian13@sha256:4c2cd1dee442c9a99924a378c7c126fac8fef14771579ef567c3f2bdd7a5122a
COPY --from=build /out/timelock /out/gocryptfs /out/gocryptfs-xray /usr/local/bin/
# Runs as root on purpose: it mounts FUSE filesystems, sets chattr +i and mlocks
# its memory. The Deployment makes it a privileged pod (see README.md).
# nosemgrep: missing-user-entrypoint -- root is required (FUSE mounts, chattr +i, mlockall)
ENTRYPOINT ["/usr/local/bin/timelock"]
# nosemgrep: missing-user -- root is required (FUSE mounts, chattr +i, mlockall)
CMD ["serve"]
