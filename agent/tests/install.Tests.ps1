Describe 'agent/install.ps1 static checks' {
    BeforeAll {
        # Static checks only: the installer is parsed, never executed.
        $installScript = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..' 'install.ps1'))
    }

    It 'parses without errors' {
        $tokens = $null
        $parseErrors = $null
        [System.Management.Automation.Language.Parser]::ParseFile($installScript, [ref]$tokens, [ref]$parseErrors) | Out-Null
        $parseErrors | Should -BeNullOrEmpty
    }

    It 'defines the expected functions and validates bad Sumatra executables' {
        $tokens = $null
        $parseErrors = $null
        $ast = [System.Management.Automation.Language.Parser]::ParseFile($installScript, [ref]$tokens, [ref]$parseErrors)
        $functions = @($ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true))
        $names = @($functions | ForEach-Object Name)
        $names | Should -Contain 'Test-SumatraExe'
        $names | Should -Contain 'Stop-OldAgent'

        $sumatraAst = $functions | Where-Object Name -eq 'Test-SumatraExe' | Select-Object -First 1
        . ([scriptblock]::Create($sumatraAst.Extent.Text))
        (Test-SumatraExe (Join-Path $TestDrive 'missing.exe')) | Should -BeFalse

        $smallFile = Join-Path $TestDrive 'small.exe'
        [IO.File]::WriteAllBytes($smallFile, [byte[]](1..10))
        (Test-SumatraExe $smallFile) | Should -BeFalse

        $installer = Join-Path $TestDrive 'SumatraPDF-3.6.1-install.exe'
        [IO.File]::WriteAllBytes($installer, [byte[]](1..10))
        (Test-SumatraExe $installer) | Should -BeFalse

        # Past the 1 MB size gate, a file without SumatraPDF version info must still be rejected.
        $big = Join-Path $TestDrive 'SumatraPDF.exe'
        $fs = [IO.File]::Create($big); $fs.SetLength(2MB); $fs.Close()
        (Test-SumatraExe $big) | Should -BeFalse
    }

    It 'contains a pinned 64-bit SumatraPDF SHA-256' {
        $source = Get-Content -LiteralPath $installScript -Raw
        $source | Should -Match '\$sumatraSha256_64\s*=\s*"[0-9a-fA-F]{64}"'
        $source | Should -Match 'Get-FileHash'
    }
}
