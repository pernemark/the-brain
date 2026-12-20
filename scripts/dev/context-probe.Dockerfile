# Probe for scripts/dev/check-build-context.sh: copies the whole build context (after .dockerignore)
# into an otherwise empty image, so the check can list exactly what `docker build .` would send.
# Never used to run anything.
FROM scratch
COPY . /context
