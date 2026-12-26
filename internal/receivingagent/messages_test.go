package receivingagent

import (
	"encoding/json"
	"testing"
)

const validTask = `{"task_id":"7f85ea4b-5daa-4a56-9fd8-4ed782f4e62c","type":"receiving","attempt":2,"payload":{"delivery_id":"D","sku":"S","expected_quantity":10,"actual_quantity":7}}`

func TestProcess(t *testing.T) {
	cases := []struct {
		name   string
		change func(map[string]json.RawMessage)
		status string
		code   string
		drop   bool
	}{
		{"недостача", nil, "completed", "", false},
		{"неверный тип задачи", func(m map[string]json.RawMessage) { m["type"] = json.RawMessage(`"other"`) }, "validation_error", "INVALID_MESSAGE", false},
		{"нет типа задачи", func(m map[string]json.RawMessage) { delete(m, "type") }, "validation_error", "INVALID_MESSAGE", false},
		{"неизвестное поле оболочки", func(m map[string]json.RawMessage) { m["extra"] = json.RawMessage(`true`) }, "validation_error", "INVALID_MESSAGE", false},
		{"нет payload", func(m map[string]json.RawMessage) { delete(m, "payload") }, "validation_error", "INVALID_MESSAGE", false},
		{"payload null", func(m map[string]json.RawMessage) { m["payload"] = json.RawMessage(`null`) }, "validation_error", "INVALID_PAYLOAD", false},
		{"payload пустой", func(m map[string]json.RawMessage) { m["payload"] = json.RawMessage(`{}`) }, "validation_error", "INVALID_PAYLOAD", false},
		{"нет task_id", func(m map[string]json.RawMessage) { delete(m, "task_id") }, "", "", true},
		{"task_id не UUID", func(m map[string]json.RawMessage) { m["task_id"] = json.RawMessage(`"bad"`) }, "", "", true},
		{"нет attempt", func(m map[string]json.RawMessage) { delete(m, "attempt") }, "", "", true},
		{"attempt вне диапазона", func(m map[string]json.RawMessage) { m["attempt"] = json.RawMessage(`5`) }, "", "", true},
		{"attempt дробный", func(m map[string]json.RawMessage) { m["attempt"] = json.RawMessage(`1.0`) }, "", "", true},
		{"attempt null", func(m map[string]json.RawMessage) { m["attempt"] = json.RawMessage(`null`) }, "", "", true},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			var fields map[string]json.RawMessage
			if err := json.Unmarshal([]byte(validTask), &fields); err != nil {
				t.Fatal(err)
			}
			if tc.change != nil {
				tc.change(fields)
			}
			data, err := json.Marshal(fields)
			if err != nil {
				t.Fatal(err)
			}
			got, processErr := Process(data, "receiving-2")
			if tc.drop {
				if got != nil || processErr == nil {
					t.Fatalf("Некоррелируемая задача не отклонена: %+v, %v", got, processErr)
				}
				return
			}
			if processErr != nil || got == nil {
				t.Fatalf("Неожиданная ошибка: %v", processErr)
			}
			if got.TaskID != "7f85ea4b-5daa-4a56-9fd8-4ed782f4e62c" || got.Attempt != 2 || got.AgentID != "receiving-2" || got.Type != "receiving" || got.Status != tc.status {
				t.Fatalf("Нарушена оболочка результата: %+v", got)
			}
			if tc.code != "" {
				if got.Result != nil || got.Error == nil || got.Error.Code != tc.code || got.Error.Retryable || len(got.Error.Details) == 0 {
					t.Fatalf("Неверная ошибка проверки: %+v", got)
				}
			} else if got.Error != nil || got.Result == nil || got.Result.ReceivingStatus != "shortage" || got.Result.QuantityDelta != -3 {
				t.Fatalf("Неверный бизнес-результат: %+v", got)
			}
			encoded, err := json.Marshal(got)
			if err != nil {
				t.Fatal(err)
			}
			var resultFields map[string]json.RawMessage
			if err := json.Unmarshal(encoded, &resultFields); err != nil {
				t.Fatal(err)
			}
			if len(resultFields) != 7 || resultFields["result"] == nil || resultFields["error"] == nil {
				t.Fatalf("Обязательные поля ответа отсутствуют: %s", encoded)
			}
		})
	}
}

func TestProcessMalformedMessage(t *testing.T) {
	for _, data := range []string{"", "{", "null", "[]", `{} {}`} {
		t.Run(data, func(t *testing.T) {
			result, err := Process([]byte(data), "receiving-1")
			if result != nil || err == nil {
				t.Fatalf("Ожидается отклонение некорректного сообщения: %+v, %v", result, err)
			}
		})
	}
}

func TestConfigValidate(t *testing.T) {
	for _, id := range []string{"receiving-1", "receiving-2", "Agent_3"} {
		if err := (Config{NATSURL: "nats://localhost:4222", AgentID: id}).Validate(); err != nil {
			t.Fatalf("Корректный идентификатор %q отклонён: %v", id, err)
		}
	}
	for _, cfg := range []Config{
		{NATSURL: "nats://localhost:4222"},
		{NATSURL: "nats://localhost:4222", AgentID: "../other"},
		{NATSURL: "nats://localhost:4222", AgentID: "with space"},
		{NATSURL: " ", AgentID: "receiving-1"},
	} {
		if err := cfg.Validate(); err == nil {
			t.Fatalf("Некорректная конфигурация принята: %+v", cfg)
		}
	}
}
