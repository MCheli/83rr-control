# syntax=docker/dockerfile:1.7
# timelock: the Go service plus gocryptfs, on distroless static (no shell, no libc).
# dist/ comes from ./build-dist.sh (CI runs it first): the static timelock binary (Go from
# go.mod, CGO off) and the official gocryptfs v2.7.0 release, checked against its sha256.
# Base digest from the registry, checked 2026-12-30.
FROM gcr.io/distroless/static-debian13@sha256:4c2cd1dee442c9a99924a378c7c126fac8fef14771579ef567c3f2bdd7a5122a
COPY dist/timelock dist/gocryptfs dist/gocryptfs-xray /usr/local/bin/
# Runs as root on purpose: it mounts FUSE filesystems, sets chattr +i and mlocks
# its memory. The Deployment makes it a privileged pod (see README.md).
# nosemgrep: missing-user-entrypoint -- root is required (FUSE mounts, chattr +i, mlockall)
ENTRYPOINT ["/usr/local/bin/timelock"]
# nosemgrep: missing-user -- root is required (FUSE mounts, chattr +i, mlockall)
CMD ["serve"]
