package receivingagent

import (
	"fmt"
	"io"
	"log/slog"
	"os"
	"path/filepath"
)

// NewLogger пишет INFO и ERROR одновременно в консоль и отдельный файл агента.
// Файл следует закрывать только после завершения Run и его NATS-обработчиков.
func NewLogger(agentID, logDir string, console io.Writer) (*slog.Logger, *os.File, error) {
	if !agentIDPattern.MatchString(agentID) {
		return nil, nil, fmt.Errorf("некорректный AGENT_ID для имени файла логов")
	}
	if err := os.MkdirAll(logDir, 0755); err != nil {
		return nil, nil, fmt.Errorf("создание каталога логов: %w", err)
	}
	file, err := os.OpenFile(filepath.Join(logDir, agentID+".log"), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0644)
	if err != nil {
		return nil, nil, fmt.Errorf("открытие файла логов: %w", err)
	}
	handler := slog.NewTextHandler(io.MultiWriter(console, file), &slog.HandlerOptions{Level: slog.LevelInfo})
	return slog.New(handler).With("agent_id", agentID), file, nil
}
