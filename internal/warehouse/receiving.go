package warehouse

import "strings"

// ValidateReceivingInput проверяет значения, в том числе при вызове без JSON.
func ValidateReceivingInput(input ReceivingInput) *ValidationError {
	var details []FieldError
	if strings.TrimSpace(input.DeliveryID) == "" {
		details = append(details, FieldError{"delivery_id", "Идентификатор поставки обязателен"})
	}
	if strings.TrimSpace(input.SKU) == "" {
		details = append(details, FieldError{"sku", "SKU обязателен"})
	}
	if input.ExpectedQuantity <= 0 {
		details = append(details, FieldError{"expected_quantity", "Ожидаемое количество должно быть положительным целым числом"})
	}
	if input.ActualQuantity < 0 {
		details = append(details, FieldError{"actual_quantity", "Фактическое количество должно быть неотрицательным целым числом"})
	}
	if len(details) > 0 {
		return invalidPayload(details)
	}
	return nil
}

// Receive проверяет данные и вычисляет результат без изменения складских остатков.
// При некорректном входе результат всегда nil.
func Receive(input ReceivingInput) (*ReceivingResult, *ValidationError) {
	if err := ValidateReceivingInput(input); err != nil {
		return nil, err
	}

	// При проверенных диапазонах разница и её модуль помещаются в int64.
	delta := input.ActualQuantity - input.ExpectedQuantity
	status := Accepted
	discrepancy := delta
	if delta < 0 {
		status = Shortage
		discrepancy = -delta
	} else if delta > 0 {
		status = Surplus
	}

	return &ReceivingResult{
		DeliveryID:          strings.TrimSpace(input.DeliveryID),
		SKU:                 strings.TrimSpace(input.SKU),
		ExpectedQuantity:    input.ExpectedQuantity,
		ActualQuantity:      input.ActualQuantity,
		ReceivingStatus:     status,
		QuantityDelta:       delta,
		DiscrepancyQuantity: discrepancy,
	}, nil
}
