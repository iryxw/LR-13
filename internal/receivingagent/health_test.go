package receivingagent

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestCheckHealth(t *testing.T) {
	cases := []struct {
		name    string
		status  int
		body    string
		wantErr bool
	}{
		{"соединение и подписка готовы", 200, `{"connections":[{"name":"receiving-1","subscriptions":1,"subscriptions_list":["warehouse.receiving.tasks"]}]}`, false},
		{"нужная подписка у другого агента", 200, `{"connections":[{"name":"receiving-2","subscriptions":1,"subscriptions_list":["warehouse.receiving.tasks"]},{"name":"receiving-1","subscriptions":0,"subscriptions_list":[]}]}`, true},
		{"нет соединений", 200, `{"connections":[]}`, true},
		{"неверная тема", 200, `{"connections":[{"name":"receiving-1","subscriptions":1,"subscriptions_list":["other"]}]}`, true},
		{"неверный JSON", 200, `{`, true},
		{"мониторинг недоступен", 503, `{}`, true},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path != "/connz" || r.URL.Query().Get("subs") != "1" {
					t.Errorf("Неверный запрос мониторинга: %s", r.URL)
				}
				w.WriteHeader(tc.status)
				_, _ = w.Write([]byte(tc.body))
			}))
			defer server.Close()
			err := CheckHealth(context.Background(), "receiving-1", server.URL+"/")
			if (err != nil) != tc.wantErr {
				t.Fatalf("Ошибка: %v; ожидается ошибка: %v", err, tc.wantErr)
			}
		})
	}
}

func TestCheckHealthInvalidAddress(t *testing.T) {
	if err := CheckHealth(context.Background(), "receiving-1", "http://[invalid"); err == nil {
		t.Fatal("Ожидалась ошибка некорректного адреса")
	}
}

func TestCheckHealthCancelledContext(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if err := CheckHealth(ctx, "receiving-1", "http://127.0.0.1:8222"); err == nil {
		t.Fatal("Отменённая проверка не должна завершаться успешно")
	}
}
