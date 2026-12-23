FROM --platform=$BUILDPLATFORM golang:1.27.2-alpine@sha256:f92b6ef800e499660581efdabdf25d9d817a9d124eaf900924f0504e7e27e12d AS build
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
