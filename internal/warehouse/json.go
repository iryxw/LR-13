package warehouse

import (
	"bytes"
	"encoding/json"
	"sort"
	"strings"
)

// DecodeReceivingInput строго разбирает JSON payload и проверяет его значения.
// Оболочка задачи и идентификаторы исполнителя относятся к будущему транспорту.
func DecodeReceivingInput(data []byte) (ReceivingInput, *ValidationError) {
	var fields map[string]json.RawMessage
	if err := json.Unmarshal(data, &fields); err != nil || fields == nil {
		return ReceivingInput{}, invalidPayload([]FieldError{{"body", "Ожидается один корректный JSON-объект"}})
	}

	var input ReceivingInput
	var details []FieldError
	// Явный список обеспечивает регистрозависимые имена полей и отличает
	// отсутствующее actual_quantity от допустимого значения 0.
	specs := []struct {
		name   string
		target any
	}{
		{"delivery_id", &input.DeliveryID},
		{"sku", &input.SKU},
		{"expected_quantity", &input.ExpectedQuantity},
		{"actual_quantity", &input.ActualQuantity},
	}
	known := make(map[string]bool, len(specs))
	for _, spec := range specs {
		known[spec.name] = true
		raw, exists := fields[spec.name]
		if !exists {
			details = append(details, FieldError{spec.name, "Обязательное поле отсутствует"})
			continue
		}
		if bytes.Equal(bytes.TrimSpace(raw), []byte("null")) {
			details = append(details, FieldError{spec.name, "Значение null недопустимо"})
			continue
		}
		// int64 отклоняет дроби, экспоненциальную запись, строки, bool и переполнение.
		if err := json.Unmarshal(raw, spec.target); err != nil {
			details = append(details, FieldError{spec.name, "Неверный тип данных или значение вне допустимого диапазона"})
		}
	}
	var unknown []string
	for name := range fields {
		if !known[name] {
			unknown = append(unknown, name)
		}
	}
	sort.Strings(unknown)
	for _, name := range unknown {
		details = append(details, FieldError{name, "Неизвестное поле"})
	}
	if len(details) > 0 {
		return ReceivingInput{}, invalidPayload(details)
	}
	if err := ValidateReceivingInput(input); err != nil {
		return ReceivingInput{}, err
	}
	input.DeliveryID = strings.TrimSpace(input.DeliveryID)
	input.SKU = strings.TrimSpace(input.SKU)
	return input, nil
}
