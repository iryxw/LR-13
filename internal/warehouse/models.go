// Package warehouse содержит независимую бизнес-логику управления складом.
package warehouse

// ReceivingInput описывает одну позицию поставки. Для JSON используйте
// DecodeReceivingInput: обычный json.Unmarshal не проверяет обязательность полей.
type ReceivingInput struct {
	DeliveryID       string `json:"delivery_id"`
	SKU              string `json:"sku"`
	ExpectedQuantity int64  `json:"expected_quantity"`
	ActualQuantity   int64  `json:"actual_quantity"`
}

type ReceivingStatus string

const (
	Accepted ReceivingStatus = "accepted"
	Shortage ReceivingStatus = "shortage"
	Surplus  ReceivingStatus = "surplus"
)

// ReceivingResult — бизнес-результат, независимый от транспортной оболочки.
type ReceivingResult struct {
	DeliveryID          string          `json:"delivery_id"`
	SKU                 string          `json:"sku"`
	ExpectedQuantity    int64           `json:"expected_quantity"`
	ActualQuantity      int64           `json:"actual_quantity"`
	ReceivingStatus     ReceivingStatus `json:"receiving_status"`
	QuantityDelta       int64           `json:"quantity_delta"`
	DiscrepancyQuantity int64           `json:"discrepancy_quantity"`
}

type FieldError struct {
	Field   string `json:"field"`
	Message string `json:"message"`
}

// ValidationError соответствует объекту error для INVALID_PAYLOAD.
// Ошибка входа не является техническим сбоем и не требует повторов.
type ValidationError struct {
	Code      string       `json:"code"`
	Message   string       `json:"message"`
	Retryable bool         `json:"retryable"`
	Details   []FieldError `json:"details"`
}

func (e *ValidationError) Error() string {
	return e.Message
}

func invalidPayload(details []FieldError) *ValidationError {
	return &ValidationError{
		Code:    "INVALID_PAYLOAD",
		Message: "Некорректные данные приёмки",
		Details: details,
	}
}
