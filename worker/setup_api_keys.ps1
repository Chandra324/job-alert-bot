$ErrorActionPreference = "Continue"
$repo = "Chandra324/job-alert-bot"
Write-Host "Saves your Adzuna / JSearch keys as GitHub secrets on $repo and checks that they arrived." -ForegroundColor Cyan
Write-Host "TIP: RIGHT-CLICK inside this window to paste. Leave a key empty and press Enter to skip it.`n" -ForegroundColor Yellow

$who = (gh api user -q .login 2>&1 | Out-String).Trim()
Write-Host "GitHub account in use: $who"
if ($who -ne "Chandra324") { Write-Host "STOP: this must be Chandra324. Run: gh auth login" -ForegroundColor Red; Read-Host "Press Enter to close"; exit 1 }

$items = @(
  @{ name = "ADZUNA_APP_ID";   ask = "Adzuna App ID" },
  @{ name = "ADZUNA_APP_KEY";  ask = "Adzuna App Key" },
  @{ name = "JSEARCH_API_KEY"; ask = "JSearch (RapidAPI) key" }
)
foreach ($i in $items) {
  $v = (Read-Host $i.ask).Trim()
  if (-not $v) { Write-Host "  skipped $($i.name)" -ForegroundColor DarkGray; continue }
  $v | gh secret set $i.name --repo $repo
  if ($LASTEXITCODE -eq 0) { Write-Host "  saved $($i.name)" -ForegroundColor Green }
  else { Write-Host "  FAILED to save $($i.name) (exit $LASTEXITCODE) - copy the red text above and send it to Claude" -ForegroundColor Red }
}

Write-Host "`nSecrets now on ${repo}:" -ForegroundColor Cyan
gh secret list --repo $repo
Write-Host "`nTell Claude: done." -ForegroundColor Green
Read-Host "Press Enter to close"
