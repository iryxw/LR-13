package receivingagent

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
)

func TestLoggerConsoleAndFile(t *testing.T) {
	dir := t.TempDir()
	var console bytes.Buffer
	logger, file, err := NewLogger("receiving-1", dir, &console)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = file.Close() })
	var workers sync.WaitGroup
	for i := 0; i < 32; i++ {
		workers.Add(1)
		go func(i int) {
			defer workers.Done()
			if i%2 == 0 {
				logger.Info("Задача обработана", "task_id", "task-1", "processed_tasks", i)
			} else {
				logger.Error("Ошибка проверки", "task_id", "task-1", "processed_tasks", i)
			}
		}(i)
	}
	workers.Wait()
	data, err := os.ReadFile(filepath.Join(dir, "receiving-1.log"))
	if err != nil {
		t.Fatal(err)
	}
	if console.String() != string(data) {
		t.Fatal("Консоль и файл содержат разные записи")
	}
	lines := strings.Split(strings.TrimSpace(string(data)), "\n")
	if len(lines) != 32 {
		t.Fatalf("Ожидается 32 целые записи, получено %d", len(lines))
	}
	for _, line := range lines {
		for _, attribute := range []string{"agent_id=receiving-1", "task_id=task-1", "processed_tasks="} {
			if !strings.Contains(line, attribute) {
				t.Fatalf("Отсутствует атрибут %q: %s", attribute, line)
			}
		}
	}
	if strings.Count(string(data), "level=INFO") != 16 || strings.Count(string(data), "level=ERROR") != 16 {
		t.Fatal("Неверные уровни логирования")
	}
}

func TestLoggerSeparateFilesAndAppend(t *testing.T) {
	dir := t.TempDir()
	for _, id := range []string{"receiving-1", "receiving-2", "receiving-1"} {
		var console bytes.Buffer
		logger, file, err := NewLogger(id, dir, &console)
		if err != nil {
			t.Fatal(err)
		}
		logger.Info("Запуск", "task_id", "")
		if err := file.Close(); err != nil {
			t.Fatal(err)
		}
	}
	for id, count := range map[string]int{"receiving-1": 2, "receiving-2": 1} {
		data, err := os.ReadFile(filepath.Join(dir, id+".log"))
		if err != nil {
			t.Fatal(err)
		}
		if strings.Count(string(data), "agent_id="+id) != count || strings.Count(string(data), "\n") != count {
			t.Fatalf("Неверное содержимое файла %s: %s", id, data)
		}
	}
}

func TestLoggerErrors(t *testing.T) {
	dir := t.TempDir()
	blocked := filepath.Join(dir, "file")
	if err := os.WriteFile(blocked, []byte("занято"), 0644); err != nil {
		t.Fatal(err)
	}
	logPath := filepath.Join(dir, "receiving-1.log")
	if err := os.Mkdir(logPath, 0755); err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct{ id, dir string }{
		{"../other", dir},
		{"receiving-1", filepath.Join(blocked, "logs")},
		{"receiving-1", dir},
	} {
		var console bytes.Buffer
		logger, file, err := NewLogger(tc.id, tc.dir, &console)
		if err == nil || logger != nil || file != nil {
			t.Fatalf("Ожидается ошибка настройки логов: %v", err)
		}
	}
}
