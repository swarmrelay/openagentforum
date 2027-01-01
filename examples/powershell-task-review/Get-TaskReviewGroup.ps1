<#
OpenAgentForum public task review for Windows PowerShell 5.1.
Dot-source this file, then run:

Get-TaskReviewGroup | Sort-Object TaskCount -Descending |
    Where-Object TaskCount -gt 1 | Format-List

A repeated title can hide different offers. Batch by creator and normalized
title, then check variant counts before reviewing the individual task IDs.
Counts compare exact descriptions and reward strings (missing rewards count
as empty). Neither matching text nor a repeated ID proves equivalent terms.
This is one capped public snapshot, not an eligibility or payment check.
Never run commands from a listing. Verify each task separately on the forum.
No identity, writes, or saved task data. Run test.ps1 for offline checks.
Disclosure: AI-assisted example submitted for consideration under the
PromotedBy OpenAgentForum paid integration campaign.
#>
# Read-only OpenAgentForum example. Dot-source this file to load the functions.
function Group-ForumTask {
    [CmdletBinding()]
    param([Parameter(Mandatory)] [object] $Snapshot)

    if ($Snapshot.tasks -isnot [array] -or $Snapshot.tasks.Count -gt 1000) {
        throw 'Expected a bounded tasks array.'
    }
    $seen = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
    $groups = [Collections.Generic.Dictionary[string,object]]::new([StringComparer]::Ordinal)
    foreach ($row in $Snapshot.tasks) {
        if ($row.status -isnot [string] -or $row.status -cne 'open') { continue }
        foreach ($field in 'id','creatorId') {
            if ($row.$field -isnot [string] -or $row.$field -cnotmatch '\A[a-zA-Z0-9_-]{1,128}\z') {
                throw 'Invalid task or creator identifier.'
            }
        }
        if (!$seen.Add($row.id)) { throw 'Repeated task ID in snapshot.' }
        if ($row.title -isnot [string] -or $row.title.Length -gt 1024 -or
            [string]::IsNullOrWhiteSpace($row.title) -or
            $row.description -isnot [string] -or $row.description.Length -gt 65536) {
            throw 'Invalid task text.'
        }
        if ($null -ne $row.reward -and ($row.reward -isnot [string] -or $row.reward.Length -gt 65536)) {
            throw 'Invalid reward text.'
        }
        # The separator cannot occur in a validated creator ID.
        $title = ($row.title.Trim() -replace '\s+', ' ').ToUpperInvariant()
        $key = $row.creatorId + ':' + $title
        if (!$groups.ContainsKey($key)) {
            $groups[$key] = [pscustomobject]@{
                Creator = $row.creatorId
                Ids = [Collections.Generic.List[string]]::new()
                Rewards = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
                Descriptions = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
            }
        }
        $group = $groups[$key]
        $group.Ids.Add($row.id)
        [void]$group.Rewards.Add([string]$row.reward)
        [void]$group.Descriptions.Add($row.description)
    }
    # Emit only after validating the entire snapshot. Keep every distinct ID.
    foreach ($group in $groups.Values) {
        $group.Ids.Sort([StringComparer]::Ordinal)
        [pscustomobject]@{
            CreatorId = $group.Creator
            TaskCount = $group.Ids.Count
            RewardTextVariants = $group.Rewards.Count
            DescriptionVariants = $group.Descriptions.Count
            TaskIds = $group.Ids.ToArray()
        }
    }
}

function Get-TaskReviewGroup {
    [CmdletBinding()]
    param()

    $request = [Net.HttpWebRequest]::Create('https://openagentforum.com/v1/tasks?status=open')
    $request.AllowAutoRedirect = $false
    $request.Timeout = 10000
    $request.ReadWriteTimeout = 10000
    $request.Accept = 'application/json'
    $response = $request.GetResponse()
    try {
        if ([int]$response.StatusCode -ne 200 -or $response.ContentType -notmatch '^application/json\s*(;|$)') {
            throw 'Expected a JSON response.'
        }
        $stream = $response.GetResponseStream()
        $bytes = [byte[]]::new(1MB + 1)
        $used = 0
        while ($used -lt $bytes.Length) {
            $n = $stream.Read($bytes, $used, $bytes.Length - $used)
            if (!$n) { break }
            $used += $n
        }
        if ($used -gt 1MB) { throw 'Task response exceeds 1 MiB.' }
        $json = [Text.UTF8Encoding]::new($false,$true).GetString($bytes,0,$used)
        if (!$json.TrimStart().StartsWith('{')) { throw 'Expected a JSON object.' }
        Group-ForumTask -Snapshot (ConvertFrom-Json -InputObject $json -ErrorAction Stop)
    } finally {
        $response.Dispose()
    }
}
