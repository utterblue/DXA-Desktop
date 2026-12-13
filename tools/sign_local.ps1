# 用本机自签名证书给 DXA-Desktop.exe 签名，并把发布者导入「受信任的根 / 受信任的发布者」。
#
# 作用：消除「Windows 已保护你的电脑」（SmartScreen 对未签名程序的拦截）。
# 只影响本机（以及导入了 dxa-local-signer.cer 的机器）；要分发给不特定用户，
# 仍需受信任 CA 的代码签名证书（见 docs/DEPLOYMENT.md「客户端签名」）。
#
# 用法（无需管理员，写入 CurrentUser 证书存储）：
#   powershell -ExecutionPolicy Bypass -File tools\sign_local.ps1
#   powershell -ExecutionPolicy Bypass -File tools\sign_local.ps1 -Exe "C:\Apps\DXA\DXA-Desktop.exe"
#   powershell -ExecutionPolicy Bypass -File tools\sign_local.ps1 -NewCert          # 强制重建证书
#   powershell -ExecutionPolicy Bypass -File tools\sign_local.ps1 -Thumbprint <指纹> # 复用指定证书（CI 用）
param(
    [string]$Exe = (Join-Path $PSScriptRoot "..\dist\DXA-Desktop.exe"),
    [string]$Subject = "CN=DXA Local Build, O=DXA Project, C=CN",
    [string]$Thumbprint = "",
    [string]$CerPath = (Join-Path $PSScriptRoot "dxa-local-signer.cer"),
    [switch]$NewCert,
    [switch]$SkipTrust
)

$ErrorActionPreference = "Stop"

function Write-Step($text) { Write-Host "→ $text" -ForegroundColor Cyan }

# 1) 找证书：指定指纹 > 已有同主题证书 > 新建
if ($Thumbprint) {
    $cert = Get-ChildItem Cert:\CurrentUser\My | Where-Object { $_.Thumbprint -eq $Thumbprint } | Select-Object -First 1
    if (-not $cert) { throw "找不到指纹为 $Thumbprint 的证书，请先不加 -Thumbprint 运行一次生成本机证书。" }
    Write-Step "复用指定证书：$($cert.Thumbprint)"
} else {
    if (-not $NewCert) {
        $cert = Get-ChildItem Cert:\CurrentUser\My -CodeSigningCert |
            Where-Object { $_.Subject -like "CN=DXA Local Build*" -and $_.HasPrivateKey } |
            Sort-Object NotAfter -Descending | Select-Object -First 1
    }
    if (-not $cert) {
        Write-Step "生成自签名代码签名证书（有效期 5 年）"
        $cert = New-SelfSignedCertificate -Type CodeSigningCert -Subject $Subject `
            -KeyUsage DigitalSignature -KeyExportPolicy Exportable -KeyLength 2048 `
            -NotAfter (Get-Date).AddYears(5) -CertStoreLocation Cert:\CurrentUser\My `
            -TextExtension @("2.5.29.37={text}1.3.6.1.5.5.7.3.3", "2.5.29.19={text}")
    }
    Write-Step "使用证书：$($cert.Thumbprint)（$($cert.Subject)）"
}

# 2) 导出公钥证书，便于其他机器导入信任
try {
    Export-Certificate -Cert $cert -FilePath $CerPath -Type CERT | Out-Null
    Write-Step "已导出公钥证书：$CerPath"
} catch {
    Write-Host "! 导出证书失败（忽略）：$($_.Exception.Message)" -ForegroundColor Yellow
}

# 3) 把发布者导入当前用户的「受信任的根证书颁发机构」与「受信任的发布者」
if (-not $SkipTrust) {
    $cer = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2 $CerPath
    foreach ($storeName in @("Root", "TrustedPublisher")) {
        $store = New-Object System.Security.Cryptography.X509Certificates.X509Store($storeName, "CurrentUser")
        $store.Open("ReadWrite")
        try {
            if (-not ($store.Certificates | Where-Object { $_.Thumbprint -eq $cer.Thumbprint })) {
                $store.Add($cer)
                Write-Step "已导入 $storeName（当前用户）"
            } else {
                Write-Step "$storeName 中已存在，跳过"
            }
        } finally { $store.Close() }
    }
}

# 4) 签名 exe（带时间戳；离线时退回无时间戳签名）
$Exe = [System.IO.Path]::GetFullPath($Exe)
if (-not (Test-Path $Exe)) { throw "找不到待签名文件：$Exe" }
Write-Step "签名 $Exe"
$signed = $false
foreach ($ts in @("http://timestamp.digicert.com", "http://timestamp.sectigo.com", "")) {
    try {
        if ($ts) {
            Set-AuthenticodeSignature -FilePath $Exe -Certificate $cert -TimestampServer $ts -HashAlgorithm SHA256 | Out-Null
        } else {
            Set-AuthenticodeSignature -FilePath $Exe -Certificate $cert -HashAlgorithm SHA256 | Out-Null
        }
        $status = (Get-AuthenticodeSignature -FilePath $Exe).Status
        if ($status -eq "Valid") { $signed = $true; break }
    } catch {
        Write-Host "! 签名失败（$(if ($ts) { $ts } else { '无时间戳' })）：$($_.Exception.Message)" -ForegroundColor Yellow
    }
}

$result = Get-AuthenticodeSignature -FilePath $Exe
Write-Host ""
Write-Host "签名状态：$($result.Status)  （Valid 表示签名有效）" -ForegroundColor $(if ($result.Status -eq "Valid") { "Green" } else { "Red" })
Write-Host "签名者：$($result.SignerCertificate.Subject)"
Write-Host "证书指纹：$($result.SignerCertificate.Thumbprint)"
if (-not $signed) { Write-Host "! 未能得到 Valid 签名，SmartScreen 可能仍会提示。" -ForegroundColor Yellow }
Write-Host ""
Write-Host "把下面这行写进环境变量后，tools\release.py 打包时会自动签名：" -ForegroundColor Gray
Write-Host "  `$env:DXA_SIGN_THUMBPRINT = `"$($cert.Thumbprint)`"" -ForegroundColor Gray
