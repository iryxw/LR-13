FROM golang:1.27.5-alpine AS builder

WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY internal ./internal
COPY agents ./agents
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /out/receiving ./agents/receiving

FROM alpine:3.23
WORKDIR /app
COPY --from=builder /out/receiving /app/receiving
ENTRYPOINT ["/app/receiving"]
