FROM --platform=$BUILDPLATFORM golang:1.27.5-alpine@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa AS build
WORKDIR /src
ENV GOTOOLCHAIN=local GOWORK=off
COPY go.mod go.sum ./
RUN go mod download && go mod verify
COPY main.go main_test.go ./
RUN go test -mod=readonly ./...
ARG TARGETOS
ARG TARGETARCH
RUN CGO_ENABLED=0 GOOS=$TARGETOS GOARCH=$TARGETARCH go build -mod=readonly -trimpath -o /out/go-h3-alt-client .

FROM scratch
COPY --from=build /out/go-h3-alt-client /go-h3-alt-client
