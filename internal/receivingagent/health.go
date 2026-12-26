package receivingagent

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"strings"
)

// CheckHealth проверяет фактическое соединение экземпляра и подписку на задачи
// через внутренний HTTP-мониторинг NATS, не создавая задач и новых соединений NATS.
func CheckHealth(ctx context.Context, agentID, monitorURL string) error {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, strings.TrimRight(monitorURL, "/")+"/connz?subs=1", nil)
	if err != nil {
		return err
	}
	response, err := http.DefaultClient.Do(req)
	if err != nil {
		return err
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		return fmt.Errorf("мониторинг NATS вернул HTTP %d", response.StatusCode)
	}
	var state struct {
		Connections []struct {
			Name          string   `json:"name"`
			Subscriptions []string `json:"subscriptions_list"`
		} `json:"connections"`
	}
	if err := json.NewDecoder(response.Body).Decode(&state); err != nil {
		return err
	}
	for _, connection := range state.Connections {
		if connection.Name == agentID {
			for _, subject := range connection.Subscriptions {
				if subject == TaskSubject {
					return nil
				}
			}
		}
	}
	return fmt.Errorf("подписка экземпляра %s на задачи не найдена", agentID)
}
