package main

import (
	"context"
	"log/slog"
	"os"
	"os/signal"
	"syscall"
	"time"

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
	if err := cfg.Validate(); err != nil {
		logger.Error("Некорректная конфигурация агента", "agent_id", cfg.AgentID, "task_id", "", "error", err)
		return 1
	}
	if len(os.Args) == 2 && os.Args[1] == "--healthcheck" {
		monitorURL := os.Getenv("NATS_MONITOR_URL")
		if monitorURL == "" {
			monitorURL = "http://nats:8222"
		}
		ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
		defer cancel()
		if err := receivingagent.CheckHealth(ctx, cfg.AgentID, monitorURL); err != nil {
			logger.Error("Агент не готов", "agent_id", cfg.AgentID, "error", err)
			return 1
		}
		return 0
	}
	logDir := os.Getenv("LOG_DIR")
	if logDir == "" {
		logDir = "logs"
	}
	fileLogger, logFile, err := receivingagent.NewLogger(cfg.AgentID, logDir, os.Stdout)
	if err != nil {
		logger.Error("Не удалось настроить логирование", "agent_id", cfg.AgentID, "task_id", "", "error", err)
		return 1
	}
	logger = fileLogger
	defer func() {
		if err := logFile.Close(); err != nil {
			slog.Error("Не удалось закрыть файл логов", "agent_id", cfg.AgentID, "task_id", "", "error", err)
		}
	}()
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	if err := receivingagent.Run(ctx, cfg, logger); err != nil {
		logger.Error("Работа агента завершена с ошибкой", "task_id", "", "error", err)
		return 1
	}
	return 0
}
