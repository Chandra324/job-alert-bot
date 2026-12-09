$ErrorActionPreference = "Stop"; trap { Write-Host ("ERROR: " + $_.Exception.Message) -ForegroundColor Red; Read-Host "Press Enter to close"; exit 1 }
Set-Location $PSScriptRoot
$repo = "Chandra324/job-alert-bot"
Write-Host "TIP: RIGHT-CLICK inside this window to paste the token." -ForegroundColor Yellow
$tok = (Read-Host "Paste your GitHub token (starts with github_pat_)").Trim()
if ($tok -notmatch '^(github_pat_|ghp_)[A-Za-z0-9_]{20,}$') { throw "That does not look like a GitHub token." }
$h = @{ Authorization = "Bearer $tok"; "User-Agent" = "setup"; Accept = "application/vnd.github+json" }
$wf = Invoke-RestMethod "https://api.github.com/repos/$repo/actions/workflows/jobbot.yml" -Headers $h
Write-Host "Token can see the workflow: $($wf.name)" -ForegroundColor Green
$tok | npx wrangler secret put GITHUB_TOKEN
Write-Host "`nDONE. The Cloudflare timer will now start the job check every 5 minutes." -ForegroundColor Green
Read-Host "Press Enter to close"
