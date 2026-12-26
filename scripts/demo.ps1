[CmdletBinding()]
param(
    [string]$BaseUrl = 'http://localhost:8000',
    [ValidateRange(2, 1000)][int]$Requests = 30,
    [ValidateRange(1, 300)][int]$ReadyTimeoutSeconds = 60
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Net.Http
$handler = [System.Net.Http.HttpClientHandler]::new()
$handler.UseProxy = $false
$client = [System.Net.Http.HttpClient]::new($handler)
$client.Timeout = [TimeSpan]::FromSeconds(30)

function Invoke-Api {
    param([string]$Path, [object]$Payload = $null)
    $method = [System.Net.Http.HttpMethod]::Get
    if ($null -ne $Payload) { $method = [System.Net.Http.HttpMethod]::Post }
    $request = [System.Net.Http.HttpRequestMessage]::new($method, $BaseUrl.TrimEnd('/') + $Path)
    $response = $null
    try {
        if ($null -ne $Payload) {
            $json = ConvertTo-Json -InputObject $Payload -Depth 10 -Compress
            $request.Content = [System.Net.Http.StringContent]::new($json, [System.Text.Encoding]::UTF8, 'application/json')
        }
        $response = $client.SendAsync($request).GetAwaiter().GetResult()
        $body = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult() | ConvertFrom-Json
        return [PSCustomObject]@{ StatusCode = [int]$response.StatusCode; Body = $body }
    }
    finally {
        if ($null -ne $response) { $response.Dispose() }
        $request.Dispose()
    }
}

try {
    Write-Host 'Лабораторная №13. Вариант 3 — Управление складом' -ForegroundColor Cyan
    Write-Host "Адрес API: $BaseUrl"
    Write-Host '1. Ожидание готовности системы...'
    $deadline = [DateTime]::UtcNow.AddSeconds($ReadyTimeoutSeconds)
    $ready = $false
    do {
        try {
            $health = Invoke-Api '/health'
            $ready = ($health.StatusCode -eq 200 -and $health.Body.nats_connected -eq $true)
        }
        catch { $ready = $false }
        if (-not $ready) { Start-Sleep -Seconds 1 }
    } while (-not $ready -and [DateTime]::UtcNow -lt $deadline)
    if (-not $ready) { throw 'Система не готова. Выполните docker compose up --build -d и проверьте docker compose ps.' }
    Write-Host '   Готово: приложение подключено к NATS.' -ForegroundColor Green

    $batch = [Guid]::NewGuid().ToString('N').Substring(0, 8)
    $scenarios = @(
        @{ Name = 'Успешная приёмка'; Actual = 10; Status = 'accepted' },
        @{ Name = 'Недостача'; Actual = 7; Status = 'shortage' },
        @{ Name = 'Излишек'; Actual = 12; Status = 'surplus' }
    )
    Write-Host '2. Бизнес-сценарии (все возвращают HTTP 200):'
    $index = 0
    foreach ($scenario in $scenarios) {
        $index++
        $payload = @{ delivery_id = "DEMO-$batch-$index"; sku = 'SKU-001'; expected_quantity = 10; actual_quantity = $scenario.Actual }
        $reply = Invoke-Api '/api/receiving' $payload
        if ($reply.StatusCode -ne 200 -or $reply.Body.status -ne 'completed' -or $reply.Body.result.receiving_status -ne $scenario.Status) {
            throw "Не пройден сценарий: $($scenario.Name). HTTP $($reply.StatusCode)"
        }
        Write-Host "   $($scenario.Name): HTTP 200; расхождение $($reply.Body.result.discrepancy_quantity); агент $($reply.Body.agent_id)"
        Write-Host "   Задача: $($reply.Body.task_id)"
    }

    Write-Host '3. Некорректные данные: отрицательное фактическое количество.'
    $invalid = Invoke-Api '/api/receiving' @{ delivery_id = "INVALID-$batch"; sku = 'SKU-001'; expected_quantity = 10; actual_quantity = -1 }
    if ($invalid.StatusCode -ne 422 -or $invalid.Body.error.code -ne 'INVALID_PAYLOAD' -or $null -ne $invalid.Body.task_id) {
        throw 'Ожидался HTTP 422 без создания задачи.'
    }
    Write-Host "   Ожидаемый HTTP 422: $($invalid.Body.error.message)" -ForegroundColor Green

    Write-Host "4. Распределение $Requests корректных задач между агентами:"
    $counts = @{}
    $taskIds = @{}
    for ($i = 1; $i -le $Requests; $i++) {
        $reply = Invoke-Api '/api/receiving' @{ delivery_id = "LOAD-$batch-$i"; sku = 'SKU-001'; expected_quantity = 10; actual_quantity = 10 }
        if ($reply.StatusCode -ne 200 -or $reply.Body.status -ne 'completed' -or $reply.Body.attempt -ne 1) {
            throw "Ошибка запроса $i из $Requests. HTTP $($reply.StatusCode)"
        }
        $agent = [string]$reply.Body.agent_id
        $taskId = [string]$reply.Body.task_id
        if ([string]::IsNullOrWhiteSpace($agent) -or $taskIds.ContainsKey($taskId)) { throw 'Не указан агент или повторился task_id.' }
        $taskIds[$taskId] = $true
        if (-not $counts.ContainsKey($agent)) { $counts[$agent] = 0 }
        $counts[$agent]++
    }
    foreach ($entry in ($counts.GetEnumerator() | Sort-Object Name)) {
        Write-Host "   $($entry.Name): $($entry.Value) задач"
    }
    if ($counts.Count -ne 2) { throw 'В серии участвовал только один агент. Проверьте готовность обоих экземпляров.' }
    Write-Host '   Строго равное распределение NATS не гарантирует.'

    Write-Host '5. Метрики оркестратора:'
    $metrics = Invoke-Api '/metrics'
    if ($metrics.StatusCode -ne 200 -or $metrics.Body.pending_tasks -ne 0) { throw 'Метрики недоступны или остались ожидающие задачи.' }
    Write-Host "   Обработано логических задач: $($metrics.Body.processed_tasks)"
    Write-Host "   Ожидающих задач: $($metrics.Body.pending_tasks)"
    Write-Host "Демонстрация завершена успешно. Swagger UI: $($BaseUrl.TrimEnd('/'))/docs" -ForegroundColor Green
}
finally {
    $client.Dispose()
    $handler.Dispose()
}
