FROM golang:1.27.2-alpine@sha256:f92b6ef800e499660581efdabdf25d9d817a9d124eaf900924f0504e7e27e12d AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY *.go ./
RUN go test -mod=readonly ./...
RUN CGO_ENABLED=0 go build -mod=readonly -trimpath -o /out/app-engine-http3-edge .

FROM scratch
COPY --from=build /out/app-engine-http3-edge /app-engine-http3-edge
ENTRYPOINT ["/app-engine-http3-edge"]
