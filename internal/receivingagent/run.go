package receivingagent

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"regexp"
	"strings"
	"time"

	"github.com/nats-io/nats.go"
)

var agentIDPattern = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`)

// Config задаётся через окружение в точке входа. Ограничение AgentID позволяет
// безопасно использовать его как имя отдельного файла логов экземпляра.
type Config struct {
	NATSURL string
	AgentID string
}

func (c Config) Validate() error {
	if !agentIDPattern.MatchString(c.AgentID) {
		return errors.New("AGENT_ID обязателен: 1–64 символа A-Z, a-z, 0-9, _ или -, первый символ — буква или цифра")
	}
	if strings.TrimSpace(c.NATSURL) == "" {
		return errors.New("NATS_URL не должен быть пустым")
	}
	return nil
}

// Run подключает агента и блокируется до отмены контекста либо закрытия NATS.
func Run(ctx context.Context, cfg Config, logger *slog.Logger) error {
	if err := cfg.Validate(); err != nil {
		return err
	}
	logger = logger.With("agent_id", cfg.AgentID)
	closed := make(chan struct{})
	drainErrors := make(chan error, 1)
	nc, err := nats.Connect(cfg.NATSURL,
		nats.Name(cfg.AgentID),
		nats.Timeout(5*time.Second),
		nats.MaxReconnects(10),
		nats.ReconnectWait(time.Second),
		nats.DrainTimeout(15*time.Second),
		nats.DisconnectErrHandler(func(_ *nats.Conn, err error) {
			if err != nil {
				logger.Error("Соединение с NATS прервано", "task_id", "", "error", err)
			}
		}),
		nats.ReconnectHandler(func(_ *nats.Conn) {
			logger.Info("Соединение с NATS восстановлено", "task_id", "")
		}),
		nats.ErrorHandler(func(_ *nats.Conn, _ *nats.Subscription, err error) {
			logger.Error("Асинхронная ошибка NATS", "task_id", "", "error", err)
			if errors.Is(err, nats.ErrDrainTimeout) {
				select {
				case drainErrors <- err:
				default:
				}
			}
		}),
		nats.ClosedHandler(func(_ *nats.Conn) { close(closed) }),
	)
	if err != nil {
		return fmt.Errorf("подключение к NATS: %w", err)
	}
	defer nc.Close()

	_, err = nc.QueueSubscribe(TaskSubject, QueueGroup, func(msg *nats.Msg) {
		response, processErr := Process(msg.Data, cfg.AgentID)
		if processErr != nil {
			logger.Error("Некоррелируемая задача отклонена", "task_id", "", "error", processErr)
			return
		}
		taskLogger := logger.With("task_id", response.TaskID, "attempt", response.Attempt)
		if response.Error != nil {
			taskLogger.Error("Ошибка проверки задачи", "code", response.Error.Code, "details", response.Error.Details)
		}
		data, marshalErr := json.Marshal(response)
		if marshalErr != nil {
			taskLogger.Error("Ошибка сериализации результата", "error", marshalErr)
			return
		}
		if publishErr := nc.Publish(ResultSubject, data); publishErr != nil {
			taskLogger.Error("Ошибка публикации результата", "error", publishErr)
			return
		}
		if flushErr := nc.FlushTimeout(5 * time.Second); flushErr != nil {
			taskLogger.Error("Не подтверждена отправка результата в NATS", "error", flushErr)
			return
		}
		taskLogger.Info("Результат отправлен в NATS", "status", response.Status)
	})
	if err != nil {
		return fmt.Errorf("подписка на задачи: %w", err)
	}
	if err := nc.FlushTimeout(5 * time.Second); err != nil {
		return fmt.Errorf("подтверждение подписки: %w", err)
	}
	logger.Info("Агент готов к обработке задач", "task_id", "", "subject", TaskSubject, "queue_group", QueueGroup)
	select {
	case <-closed:
		return errors.New("соединение с NATS закрыто до завершения работы агента")
	case <-ctx.Done():
	}
	logger.Info("Завершение работы: ожидание обработки принятых задач", "task_id", "")
	if err := nc.Drain(); err != nil {
		return fmt.Errorf("завершение работы NATS: %w", err)
	}
	// Drain асинхронный: ждём ClosedHandler перед закрытием файла логов.
	timer := time.NewTimer(20 * time.Second)
	defer timer.Stop()
	select {
	case <-closed:
		select {
		case err := <-drainErrors:
			return fmt.Errorf("таймаут обработки оставшихся задач: %w", err)
		default:
		}
		logger.Info("Агент корректно завершил работу", "task_id", "")
		return nil
	case <-timer.C:
		return errors.New("превышено время завершения работы агента")
	}
}
