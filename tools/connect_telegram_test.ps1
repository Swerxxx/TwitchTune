param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^https://twitchtune-bot-test\.[a-z0-9-]+\.workers\.dev/?$')]
    [string]$WorkerUrl,
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^@?[A-Za-z0-9_]{5,32}$')]
    [string]$BotUsername,
    [switch]$KeepSyncKey
)

$ErrorActionPreference = 'Stop'
$WorkerUrl = $WorkerUrl.TrimEnd('/')
$BotUsername = $BotUsername.TrimStart('@')
$config = Join-Path (Split-Path -Parent $PSScriptRoot) 'cloud/telegram/wrangler.jsonc'
$profileTool = Join-Path $PSScriptRoot 'telegram_test_profile.py'
$python = Get-Command py.exe, python.exe -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $python) { throw 'Для проверки подключения нужен Python с зависимостями TwitchTune.' }
$wrangler = Get-Command wrangler.cmd, wrangler, npx.cmd, npx -ErrorAction SilentlyContinue |
    Select-Object -First 1
if ($wrangler) {
    $wranglerCommand = $wrangler.Source
    $wranglerPrefix = if ($wrangler.Name -like 'npx*') { @('--no-install', 'wrangler') } else { @() }
} else {
    $node = Get-ChildItem "$env:LOCALAPPDATA/Programs/Node.js/node-*/node.exe" -File -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    $cli = Get-ChildItem "$env:LOCALAPPDATA/npm-cache/_npx/*/node_modules/wrangler/bin/wrangler.js" -File -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not ($node -and $cli)) { throw 'Запусти скрипт из терминала, где доступен Wrangler или npx.' }
    $wranglerCommand = $node.FullName
    $wranglerPrefix = @($cli.FullName)
}

function New-SyncSecret {
    $bytes = New-Object byte[] 32
    $random = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $random.GetBytes($bytes) } finally { $random.Dispose() }
    return [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
}

function Invoke-Telegram([string]$Method, [hashtable]$Body = @{}) {
    $parameters = @{
        Uri = "https://api.telegram.org/bot$($botToken)/$Method"
        Method = 'Post'
        ContentType = 'application/json'
        Body = ($Body | ConvertTo-Json -Compress)
        MaximumRedirection = 0
        TimeoutSec = 15
    }
    try {
        $result = Invoke-RestMethod @parameters
    } catch {
        throw "Telegram не выполнил $Method. Проверь связь и токен тестового бота."
    }
    if (-not $result.ok) { throw "Telegram отклонил $Method." }
    return $result.result
}

$health = Invoke-RestMethod -Uri "$WorkerUrl/health" -MaximumRedirection 0 -TimeoutSec 15
if (-not $health.ok) { throw 'Тестовый Worker или его D1 недоступны.' }
$secureToken = Read-Host "Токен тестового бота @$BotUsername" -AsSecureString
$pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureToken)
try {
    $botToken = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer).Trim()
    if ($botToken -notmatch '^[0-9]+:[A-Za-z0-9_-]+$') { throw 'Не удалось распознать формат токена Telegram.' }
    $bot = Invoke-Telegram 'getMe'
    if ($bot.username -ine $BotUsername) {
        throw "Токен принадлежит @$($bot.username). Ожидался @$BotUsername."
    }
    $webhook = "$WorkerUrl/telegram/webhook"
    $before = Invoke-Telegram 'getWebhookInfo'
    if ($before.url -and $before.url -ne $webhook) {
        throw "У @$BotUsername уже установлен webhook на другой адрес."
    }

    $webhookSecret = New-SyncSecret
    $bindings = @{
        TELEGRAM_BOT_TOKEN = $botToken
        TELEGRAM_WEBHOOK_SECRET = $webhookSecret
    }
    if (-not $KeepSyncKey) {
        $desktopKey = New-SyncSecret
        $bindings['DESKTOP_SYNC_KEY'] = $desktopKey
    }
    $secrets = $bindings | ConvertTo-Json -Compress
    $secrets | & $wranglerCommand @wranglerPrefix secret bulk --env test --config $config
    if ($LASTEXITCODE) { throw 'Wrangler не сохранил секреты тестового Worker.' }

    if (-not $KeepSyncKey) {
        $desktopKey | & $python.Source $profileTool $WorkerUrl save
        if ($LASTEXITCODE) { throw 'Не удалось подтвердить ключ Worker и сохранить его в тестовом профиле.' }
    }
    $webhookSecret | & $python.Source $profileTool $WorkerUrl verify-webhook
    if ($LASTEXITCODE) { throw 'Не удалось подтвердить подпись запроса к webhook тестового Worker.' }

    if (-not (Invoke-Telegram 'setWebhook' @{
        url = $webhook
        secret_token = $webhookSecret
        allowed_updates = @('message', 'callback_query')
        max_connections = 1
        drop_pending_updates = $false
    })) { throw 'Telegram не подтвердил установку webhook.' }
    $after = Invoke-Telegram 'getWebhookInfo'
    if ($after.url -ne $webhook) { throw 'Telegram сообщил другой адрес webhook.' }
    if (@($after.allowed_updates).Count -ne 2 -or 'message' -notin $after.allowed_updates -or
        'callback_query' -notin $after.allowed_updates) {
        throw 'Telegram сообщил неожиданный набор обновлений webhook.'
    }
    $profile = Join-Path (Split-Path -Parent $PSScriptRoot) 'telegram-test-profile'
    $reportPath = Join-Path $profile 'telegram-webhook-status.json'
    $report = [ordered]@{
        username = $bot.username
        webhook = $after.url
        pending_updates = [int]$after.pending_update_count
        allowed_updates = @($after.allowed_updates)
        reported_delivery_error = [bool]$after.last_error_date
        verified_at = [DateTime]::UtcNow.ToString('o')
    }
    $report | ConvertTo-Json -Compress | Set-Content -LiteralPath $reportPath -Encoding utf8
    Write-Host "Webhook @$BotUsername подключён к $WorkerUrl."
    if (-not $KeepSyncKey) {
        Write-Host 'Ключ сохранён в хранилище Windows. Настройки записаны в отдельный тестовый профиль TwitchTune.'
    }
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
    $secureToken.Dispose()
    $botToken = $null
    $bindings = $null
    $secrets = $null
    $desktopKey = $null
    $webhookSecret = $null
}
