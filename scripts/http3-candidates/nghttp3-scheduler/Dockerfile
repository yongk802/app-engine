FROM alpine:3.23.3@sha256:25109184c71bdad752c8312a8623239686a9a2071e8825f20acb8f2198c3f659 AS build
RUN apk add --no-cache build-base=0.5-r3 ca-certificates=20261020-r0
WORKDIR /build
COPY build-nghttp3.sh scheduler-probe.c ./
RUN sh build-nghttp3.sh 1.13.1 07160f28af3ddc3e8b95c8bbefe08c650e7cf303375141b6ca35cc89b319f70d stock after-upload-fin
RUN sh build-nghttp3.sh 1.15.0 0e431c81eb2d3df5ced048d6e942925ff922ad053e76a0274eea7b164c9b776e incremental after-partial-upload

FROM scratch
COPY --from=build /artifacts/ /
