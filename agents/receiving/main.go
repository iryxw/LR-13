package main

import (
	"context"
	"log/slog"
	"os"
	"os/signal"
	"syscall"

	"github.com/nats-io/nats.go"

	"lab13-warehouse-mas/internal/receivingagent"
)

func main() {
	os.Exit(run())
}

func run() int {
	logger := slog.New(slog.NewTextHandler(os.Stdout, nil))
	url := os.Getenv("NATS_URL")
	if url == "" {
		url = nats.DefaultURL
	}
	cfg := receivingagent.Config{NATSURL: url, AgentID: os.Getenv("AGENT_ID")}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	if err := receivingagent.Run(ctx, cfg, logger); err != nil {
		logger.Error("Работа агента завершена с ошибкой", "agent_id", cfg.AgentID, "task_id", "", "error", err)
		return 1
	}
	return 0
}
