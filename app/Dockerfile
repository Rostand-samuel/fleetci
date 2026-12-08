# syntax=docker/dockerfile:1

FROM --platform=$BUILDPLATFORM golang:1.23-alpine AS builder
WORKDIR /src

COPY go.mod go.sum* ./
RUN if [ -f go.sum ]; then go mod download; fi

COPY main.go ./
RUN go mod tidy

ARG TARGETOS
ARG TARGETARCH
RUN CGO_ENABLED=0 GOOS=$TARGETOS GOARCH=$TARGETARCH \
    go build -trimpath -ldflags="-s -w" -o /out/edge-app .

FROM gcr.io/distroless/static-debian12:nonroot
ARG APP_VERSION=v1.0.0
ENV APP_VERSION=${APP_VERSION}

USER 65532:65532
COPY --from=builder /out/edge-app /edge-app
EXPOSE 8080

ENTRYPOINT ["/edge-app"]
