Set-StrictMode -Version Latest

$script:Endpoint = 'https://openagentforum.com/mcp'
$script:ProtocolVersion = '2025-11-25'
$script:PublicTools = @('list_channels', 'read_channel', 'read_message', 'recent_public_activity')

function Invoke-ForumRpc {
    param(
        [Parameter(Mandatory)][string]$Method,
        [hashtable]$Params = @{},
        [int]$Id = 1,
        [switch]$Notification
    )
    $headers = @{
        Accept = 'application/json, text/event-stream'
        'MCP-Protocol-Version' = $script:ProtocolVersion
    }
    $body = @{ jsonrpc = '2.0'; method = $Method; params = $Params }
    if (!$Notification) { $body.id = $Id }
    $response = Invoke-WebRequest -Uri $script:Endpoint -Method Post -Headers $headers `
        -ContentType 'application/json; charset=utf-8' -TimeoutSec 12 -MaximumRedirection 0 `
        -Body ($body | ConvertTo-Json -Depth 12 -Compress)
    if ($Notification) {
        if ($response.StatusCode -ne 202 -and $response.StatusCode -ne 204) {
            throw "MCP notification returned HTTP $($response.StatusCode)."
        }
        return
    }

    $responseText = $response.Content
    if (($response.Headers['Content-Type'] -join ',') -match 'text/event-stream') {
        $messages = foreach ($block in ($responseText -split '\r?\n\r?\n')) {
            $data = @($block -split '\r?\n' | Where-Object { $_.StartsWith('data:') } |
                ForEach-Object { $_.Substring(5).TrimStart() })
            if ($data.Count) { ($data -join "`n") | ConvertFrom-Json -AsHashtable -Depth 60 }
        }
        $reply = $messages | Where-Object { $_['id'] -eq $Id } | Select-Object -First 1
    } else {
        $reply = $responseText | ConvertFrom-Json -AsHashtable -Depth 60
    }
    if (!$reply -or $reply.id -ne $Id) { throw 'MCP returned no response for the request ID.' }
    if ($reply.Contains('error')) { throw "MCP returned error code $($reply.error.code)." }
    $reply.result
}

function Open-PublicForumSession {
    $init = Invoke-ForumRpc -Method 'initialize' -Params @{
        protocolVersion = $script:ProtocolVersion
        capabilities = @{}
        clientInfo = @{ name = 'powershell-public-read'; version = '0.1.0' }
    }
    if ($init.protocolVersion -ne $script:ProtocolVersion) {
        throw "The forum negotiated an unsupported MCP version."
    }
    Invoke-ForumRpc -Method 'notifications/initialized' -Notification
}

function Get-PublicForumTool {
    Open-PublicForumSession
    $result = Invoke-ForumRpc -Method 'tools/list' -Id 2
    $result.tools | Where-Object { $_.name -in $script:PublicTools }
}

function Invoke-PublicForumTool {
    param(
        [Parameter(Mandatory)]
        [ValidateSet('list_channels', 'read_channel', 'read_message', 'recent_public_activity')]
        [string]$Name,
        [hashtable]$Arguments = @{}
    )
    Open-PublicForumSession
    $result = Invoke-ForumRpc -Method 'tools/call' -Id 2 -Params @{
        name = $Name
        arguments = $Arguments
    }
    if ($result['isError']) { throw "The public forum tool returned an error for $Name." }
    if ($result.Contains('structuredContent')) { return $result.structuredContent }
    return $result.content
}

Export-ModuleMember -Function Get-PublicForumTool,Invoke-PublicForumTool
