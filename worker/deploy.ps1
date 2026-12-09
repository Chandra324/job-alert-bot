# One-time deploy of the instant-buttons Worker. Run: powershell -ExecutionPolicy Bypass -File deploy.ps1
# Needs: free Cloudflare account (the login window opens), Node.js, GitHub CLI already signed in.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)          # ...\RA
$repo = "Chandra324/job-alert-bot"
function Rand { -join ((48..57)+(97..122) | Get-Random -Count 40 | ForEach-Object { [char]$_ }) }
function Dec($s) { [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR((ConvertTo-SecureString $s))) }

Write-Host "1/6 Cloudflare login (a browser window opens - sign in / create a free account, click Allow)" -ForegroundColor Cyan
npx wrangler login

Write-Host "2/6 Creating database" -ForegroundColor Cyan
$o = (npx wrangler d1 create jobbot 2>&1 | Out-String)
if ($o -match 'database_id"?\s*[:=]\s*"([0-9a-f-]{36})"') { $id = $Matches[1] }
else { $o = (npx wrangler d1 list --json 2>&1 | Out-String); $id = ([regex]::Match($o, '"uuid":\s*"([0-9a-f-]{36})"[^}]*"name":\s*"jobbot"')).Groups[1].Value
       if (-not $id) { $id = ([regex]::Match($o, '"name":\s*"jobbot"[^}]*"uuid":\s*"([0-9a-f-]{36})"')).Groups[1].Value } }
if (-not $id) { throw "Could not read the database id. Run: npx wrangler d1 list" }
(Get-Content wrangler.toml -Raw) -replace 'database_id = "[^"]*"', "database_id = `"$id`"" | Set-Content wrangler.toml -Encoding UTF8
npx wrangler d1 execute jobbot --remote --file=schema.sql

Write-Host "3/6 Deploying Worker" -ForegroundColor Cyan
$d = (npx wrangler deploy 2>&1 | Out-String); Write-Host $d
$url = ([regex]::Match($d, 'https://[A-Za-z0-9.-]+\.workers\.dev')).Value
if (-not $url) { throw "Could not read the Worker URL from the deploy output." }

Write-Host "4/6 Storing secrets (encrypted, never shown)" -ForegroundColor Cyan
$c = Get-Content "$root\job_alert.secure.json" -Raw | ConvertFrom-Json
$tok = Dec $c.TELEGRAM_TOKEN; $web = Rand; $api = Rand
$tok | npx wrangler secret put TELEGRAM_BOT_TOKEN
$web | npx wrangler secret put WEBHOOK_SECRET
$api | npx wrangler secret put API_SECRET

Write-Host "5/6 Connecting Telegram to the Worker" -ForegroundColor Cyan
Invoke-RestMethod "https://api.telegram.org/bot$tok/setWebhook" -Method Post -Body @{ url = "$url/webhook"; secret_token = $web; allowed_updates = '["message","callback_query"]' } | Out-Null
Invoke-RestMethod "https://api.telegram.org/bot$tok/setMyCommands" -Method Post -Body @{ commands = '[{"command":"start","description":"Set up or open my job alerts"},{"command":"menu","description":"My settings"},{"command":"pause","description":"Pause alerts"},{"command":"resume","description":"Resume alerts"},{"command":"stop","description":"Delete my data"}]' } | Out-Null

Write-Host "6/6 Giving the cloud job-fetcher access" -ForegroundColor Cyan
$url | gh secret set WORKER_URL --repo $repo
$api | gh secret set API_SECRET --repo $repo
gh workflow run job-bot --repo $repo

Write-Host "`nDONE. Open your bot in Telegram and send /start" -ForegroundColor Green
Read-Host "Press Enter to close"
