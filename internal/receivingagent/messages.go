// Package receivingagent связывает контракты сообщений с бизнес-логикой приёмки.
package receivingagent

import (
	"encoding/json"
	"errors"
	"regexp"
	"sort"

	"lab13-warehouse-mas/internal/warehouse"
)

const (
	TaskSubject   = "warehouse.receiving.tasks"
	ResultSubject = "warehouse.receiving.results"
	QueueGroup    = "warehouse.receiving.workers"
)

var taskIDPattern = regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$`)

// Task содержит транспортную оболочку; payload разбирается существующим декодером.
type Task struct {
	TaskID  string          `json:"task_id"`
	Type    string          `json:"type"`
	Attempt int             `json:"attempt"`
	Payload json.RawMessage `json:"payload"`
}

type TaskError struct {
	Code      string                 `json:"code"`
	Message   string                 `json:"message"`
	Retryable bool                   `json:"retryable"`
	Details   []warehouse.FieldError `json:"details"`
}

type Response struct {
	TaskID  string                     `json:"task_id"`
	Type    string                     `json:"type"`
	Attempt int                        `json:"attempt"`
	AgentID string                     `json:"agent_id"`
	Status  string                     `json:"status"`
	Result  *warehouse.ReceivingResult `json:"result"`
	Error   *TaskError                 `json:"error"`
}

// Process возвращает ошибку Go только для некоррелируемого сообщения:
// такой ответ нельзя публиковать. Остальные ошибки входят в Response.
func Process(data []byte, agentID string) (*Response, error) {
	var fields map[string]json.RawMessage
	if err := json.Unmarshal(data, &fields); err != nil || fields == nil {
		return nil, errors.New("ожидается корректный JSON-объект задачи")
	}
	var task Task
	if err := json.Unmarshal(fields["task_id"], &task.TaskID); err != nil || !taskIDPattern.MatchString(task.TaskID) {
		return nil, errors.New("отсутствует корректный task_id UUID v4")
	}
	if err := json.Unmarshal(fields["attempt"], &task.Attempt); err != nil || task.Attempt < 1 || task.Attempt > 4 {
		return nil, errors.New("отсутствует корректный attempt от 1 до 4")
	}
	response := &Response{TaskID: task.TaskID, Type: "receiving", Attempt: task.Attempt, AgentID: agentID}
	var details []warehouse.FieldError
	if err := json.Unmarshal(fields["type"], &task.Type); err != nil || task.Type != "receiving" {
		details = append(details, warehouse.FieldError{Field: "type", Message: "Тип задачи должен быть receiving"})
	}
	var exists bool
	task.Payload, exists = fields["payload"]
	if !exists {
		details = append(details, warehouse.FieldError{Field: "payload", Message: "Обязательное поле отсутствует"})
	}
	var unknown []string
	for key := range fields {
		if key != "task_id" && key != "type" && key != "attempt" && key != "payload" {
			unknown = append(unknown, key)
		}
	}
	sort.Strings(unknown)
	for _, key := range unknown {
		details = append(details, warehouse.FieldError{Field: key, Message: "Неизвестное поле"})
	}
	if len(details) > 0 {
		response.Status = "validation_error"
		response.Error = &TaskError{Code: "INVALID_MESSAGE", Message: "Некорректная оболочка задачи", Details: details}
		return response, nil
	}
	input, validationErr := warehouse.DecodeReceivingInput(task.Payload)
	if validationErr == nil {
		response.Result, validationErr = warehouse.Receive(input)
	}
	if validationErr != nil {
		response.Status = "validation_error"
		response.Error = &TaskError{
			Code: validationErr.Code, Message: validationErr.Message,
			Retryable: validationErr.Retryable, Details: validationErr.Details,
		}
		return response, nil
	}
	response.Status = "completed"
	return response, nil
}
