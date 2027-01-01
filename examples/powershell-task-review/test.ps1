$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/Get-TaskReviewGroup.ps1"

function Assert-Rejected($snapshot) {
    try { $null = Group-ForumTask $snapshot } catch { return }
    throw 'Expected rejection'
}

$inputData = ConvertFrom-Json @"
{"tasks":[
 {"status":"open","id":"b","reward":"untrusted","creatorId":"p","title":"  Build   IT","description":"text"},
 {"status":"open","id":"a","creatorId":"p","title":"build it","description":"Text"},
 {"status":"open","id":"c","creatorId":"p","title":"build\tit","description":"text"},
 {"status":"open","id":"d","creatorId":"P","title":"build it","description":"text"},
 {"status":"open","id":"e","creatorId":"p","title":"other","description":"text"},
 {"status":"closed","id":"f","creatorId":"p","title":"build it","description":"text"}
]}
"@
$groups = @(Group-ForumTask $inputData)
if ($groups.Count -ne 3) { throw 'Unexpected grouping' }
$batch = $groups | Where-Object TaskCount -eq 3
if ($batch.RewardTextVariants -ne 2 -or $batch.DescriptionVariants -ne 2 -or ($batch.TaskIds -join ',') -cne 'a,b,c') {
    throw 'Distinct text or IDs lost'
}
if (($groups | ConvertTo-Json) -match '"text"|build|untrusted') { throw 'Raw text leaked' }
if (@(Group-ForumTask @{tasks=@()}).Count) { throw 'Expected empty result' }
Assert-Rejected @{}
Assert-Rejected @{tasks=@($inputData.tasks[0]) * 1001}
Assert-Rejected @{tasks=@($inputData.tasks[0],$inputData.tasks[0])}
$inputData.tasks[1].id = "a$([char]27)"
Assert-Rejected $inputData
$inputData.tasks[1].id = 'a'
$inputData.tasks[1].title = @('not a string')
Assert-Rejected $inputData
'Offline checks passed'
