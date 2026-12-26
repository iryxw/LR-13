package warehouse

import (
	"encoding/json"
	"math"
	"testing"
)

func TestDecodeReceivingInput(t *testing.T) {
	cases := []struct {
		name string
		data string
		want ReceivingInput
	}{
		{"корректный JSON", `{"delivery_id":"D","sku":"S","expected_quantity":10,"actual_quantity":10}`, ReceivingInput{"D", "S", 10, 10}},
		{"нулевое фактическое количество", `{"delivery_id":"D","sku":"S","expected_quantity":10,"actual_quantity":0}`, ReceivingInput{"D", "S", 10, 0}},
		{"нормализация и сохранение регистра", `{"delivery_id":"  Del-1\t","sku":"\nSku-1  ","expected_quantity":1,"actual_quantity":2}`, ReceivingInput{"Del-1", "Sku-1", 1, 2}},
		{"верхняя граница int64", `{"delivery_id":"D","sku":"S","expected_quantity":9223372036854775807,"actual_quantity":9223372036854775807}`, ReceivingInput{"D", "S", math.MaxInt64, math.MaxInt64}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			got, err := DecodeReceivingInput([]byte(tc.data))
			if err != nil || got != tc.want {
				t.Fatalf("Получено %+v, %v; ожидается %+v", got, err, tc.want)
			}
			if _, err := Receive(got); err != nil {
				t.Fatalf("Декодированный вход не прошёл обработку: %v", err)
			}
		})
	}
}

func TestDecodeReceivingInputInvalidJSON(t *testing.T) {
	cases := []struct {
		name string
		data string
	}{
		{"пустое тело", ""},
		{"незавершённый JSON", `{"delivery_id":`},
		{"лишняя запятая", `{"delivery_id":"D",}`},
		{"несколько объектов", `{} {}`},
		{"мусор после объекта", `{} text`},
		{"массив", `[]`},
		{"строка", `"text"`},
		{"число", `1`},
		{"логическое значение", `true`},
		{"null вместо объекта", `null`},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			got, err := DecodeReceivingInput([]byte(tc.data))
			checkValidationError(t, err, "body")
			if got != (ReceivingInput{}) {
				t.Fatalf("Некорректный вход должен возвращать нулевую структуру: %+v", got)
			}
		})
	}
}

func TestDecodeReceivingInputInvalidFields(t *testing.T) {
	cases := []struct {
		name  string
		field string
		value string // Пустая строка означает отсутствие поля.
	}{
		{"нет поставки", "delivery_id", ""},
		{"нет SKU", "sku", ""},
		{"нет ожидаемого количества", "expected_quantity", ""},
		{"нет фактического количества", "actual_quantity", ""},
		{"пустая поставка", "delivery_id", `""`},
		{"пустой SKU", "sku", `""`},
		{"нулевое ожидаемое", "expected_quantity", `0`},
		{"отрицательное ожидаемое", "expected_quantity", `-1`},
		{"отрицательное фактическое", "actual_quantity", `-1`},
		{"поставка null", "delivery_id", `null`},
		{"SKU null", "sku", `null`},
		{"ожидаемое null", "expected_quantity", `null`},
		{"фактическое null", "actual_quantity", `null`},
		{"поставка числом", "delivery_id", `123`},
		{"SKU числом", "sku", `123`},
		{"SKU объектом", "sku", `{}`},
		{"ожидаемое строкой", "expected_quantity", `"10"`},
		{"фактическое строкой", "actual_quantity", `"10"`},
		{"ожидаемое дробью", "expected_quantity", `1.5`},
		{"фактическое дробью", "actual_quantity", `1.5`},
		{"ожидаемое с десятичной точкой", "expected_quantity", `10.0`},
		{"фактическое с десятичной точкой", "actual_quantity", `10.0`},
		{"ожидаемое логическим значением", "expected_quantity", `true`},
		{"фактическое логическим значением", "actual_quantity", `false`},
		{"фактическое массивом", "actual_quantity", `[]`},
		{"переполнение ожидаемого", "expected_quantity", `9223372036854775808`},
		{"переполнение фактического", "actual_quantity", `9223372036854775808`},
		{"ниже минимального int64", "actual_quantity", `-9223372036854775809`},
		{"неизвестное поле", "extra", `1`},
		{"неверный регистр имени", "SKU", `"S"`},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			fields := map[string]json.RawMessage{
				"delivery_id":       json.RawMessage(`"D"`),
				"sku":               json.RawMessage(`"S"`),
				"expected_quantity": json.RawMessage(`10`),
				"actual_quantity":   json.RawMessage(`10`),
			}
			if tc.value == "" {
				delete(fields, tc.field)
			} else {
				fields[tc.field] = json.RawMessage(tc.value)
			}
			data, marshalErr := json.Marshal(fields)
			if marshalErr != nil {
				t.Fatal(marshalErr)
			}
			got, err := DecodeReceivingInput(data)
			checkValidationError(t, err, tc.field)
			if got != (ReceivingInput{}) {
				t.Fatalf("Частично разобранный вход не должен возвращаться: %+v", got)
			}
		})
	}
	t.Run("пустой объект", func(t *testing.T) {
		_, err := DecodeReceivingInput([]byte(`{}`))
		if err == nil || len(err.Details) != 4 {
			t.Fatalf("Ожидаются четыре отсутствующих обязательных поля: %+v", err)
		}
	})
}
