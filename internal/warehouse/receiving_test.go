package warehouse

import (
	"encoding/json"
	"math"
	"reflect"
	"testing"
)

func TestReceive(t *testing.T) {
	cases := []struct {
		name        string
		expected    int64
		actual      int64
		status      ReceivingStatus
		delta       int64
		discrepancy int64
	}{
		{"успешная приёмка", 10, 10, Accepted, 0, 0},
		{"недостача", 10, 7, Shortage, -3, 3},
		{"излишек", 10, 12, Surplus, 2, 2},
		{"полная недостача", 10, 0, Shortage, -10, 10},
		{"максимальные совпадающие количества", math.MaxInt64, math.MaxInt64, Accepted, 0, 0},
		{"максимальная недостача", math.MaxInt64, 0, Shortage, -math.MaxInt64, math.MaxInt64},
		{"максимальный излишек", 1, math.MaxInt64, Surplus, math.MaxInt64 - 1, math.MaxInt64 - 1},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			input := ReceivingInput{"  Del-001\t", "\nSku-001  ", tc.expected, tc.actual}
			original := input
			got, err := Receive(input)
			if err != nil {
				t.Fatalf("Неожиданная ошибка: %v", err)
			}
			want := ReceivingResult{"Del-001", "Sku-001", tc.expected, tc.actual, tc.status, tc.delta, tc.discrepancy}
			if got == nil || *got != want {
				t.Fatalf("Результат: %+v; ожидается: %+v", got, want)
			}
			if input != original {
				t.Fatal("Исходные данные изменены")
			}
			again, againErr := Receive(input)
			if againErr != nil || !reflect.DeepEqual(got, again) {
				t.Fatal("Повторная обработка дала другой результат")
			}
		})
	}
}

func TestReceiveValidation(t *testing.T) {
	cases := []struct {
		name  string
		input ReceivingInput
		field string
	}{
		{"отрицательное фактическое количество", ReceivingInput{"D", "S", 10, -1}, "actual_quantity"},
		{"нулевое ожидаемое количество", ReceivingInput{"D", "S", 0, 0}, "expected_quantity"},
		{"отрицательное ожидаемое количество", ReceivingInput{"D", "S", -1, 0}, "expected_quantity"},
		{"минимальное int64 фактическое", ReceivingInput{"D", "S", 1, math.MinInt64}, "actual_quantity"},
		{"минимальное int64 ожидаемое", ReceivingInput{"D", "S", math.MinInt64, 0}, "expected_quantity"},
		{"пустой SKU", ReceivingInput{"D", "", 1, 0}, "sku"},
		{"SKU из пробелов", ReceivingInput{"D", " \t\n", 1, 0}, "sku"},
		{"пустой идентификатор поставки", ReceivingInput{"", "S", 1, 0}, "delivery_id"},
		{"идентификатор из пробелов", ReceivingInput{" \t\n", "S", 1, 0}, "delivery_id"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			result, err := Receive(tc.input)
			if result != nil {
				t.Fatalf("При ошибке не должно быть результата: %+v", result)
			}
			checkValidationError(t, err, tc.field)
		})
	}
	t.Run("несколько нарушений", func(t *testing.T) {
		result, err := Receive(ReceivingInput{ActualQuantity: -1})
		if result != nil || err == nil || len(err.Details) != 4 {
			t.Fatalf("Ожидаются четыре нарушения без результата: %+v, %+v", result, err)
		}
	})
}

func checkValidationError(t *testing.T, err *ValidationError, field string) {
	t.Helper()
	if err == nil {
		t.Fatal("Ожидалась ошибка валидации")
	}
	if err.Code != "INVALID_PAYLOAD" || err.Retryable || err.Error() != "Некорректные данные приёмки" {
		t.Fatalf("Неверные свойства ошибки: %+v", err)
	}
	for _, detail := range err.Details {
		if detail.Field == field && detail.Message != "" {
			return
		}
	}
	t.Fatalf("Нет описания ошибки поля %q: %+v", field, err.Details)
}

func TestReceivingResultJSON(t *testing.T) {
	result, err := Receive(ReceivingInput{"D", "S", 10, 7})
	if err != nil {
		t.Fatal(err)
	}
	data, marshalErr := json.Marshal(result)
	if marshalErr != nil {
		t.Fatal(marshalErr)
	}
	want := `{"delivery_id":"D","sku":"S","expected_quantity":10,"actual_quantity":7,"receiving_status":"shortage","quantity_delta":-3,"discrepancy_quantity":3}`
	if string(data) != want {
		t.Fatalf("JSON результата: %s; ожидается: %s", data, want)
	}
}

func TestValidationErrorJSON(t *testing.T) {
	_, err := Receive(ReceivingInput{"D", "S", 10, -1})
	if err == nil {
		t.Fatal("Ожидалась ошибка")
	}
	data, marshalErr := json.Marshal(err)
	if marshalErr != nil {
		t.Fatal(marshalErr)
	}
	var got map[string]json.RawMessage
	if decodeErr := json.Unmarshal(data, &got); decodeErr != nil {
		t.Fatal(decodeErr)
	}
	if len(got) != 4 || string(got["code"]) != `"INVALID_PAYLOAD"` || string(got["retryable"]) != "false" {
		t.Fatalf("Неверный контракт ошибки: %s", data)
	}
	var details []map[string]string
	if decodeErr := json.Unmarshal(got["details"], &details); decodeErr != nil {
		t.Fatal(decodeErr)
	}
	if len(details) != 1 || len(details[0]) != 2 || details[0]["field"] != "actual_quantity" || details[0]["message"] == "" {
		t.Fatalf("Неверный контракт details: %s", got["details"])
	}
}
