$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)

function Limit-UiaText([string]$value) {
    if ($value.Length -le 240) { return $value }
    $length = 240
    if ([char]::IsHighSurrogate($value[239]) -and [char]::IsLowSurrogate($value[240])) { $length-- }
    return $value.Substring(0, $length)
}

Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class UiaWindow {
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
}
'@

function New-UiaCondition($selector) {
    $conditions = [Collections.Generic.List[Windows.Automation.Condition]]::new()
    $conditions.Add([Windows.Automation.Automation]::ControlViewCondition)
    if ($selector.name) {
        $conditions.Add([Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::NameProperty, $selector.name))
    }
    if ($selector.automationId) {
        $conditions.Add([Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::AutomationIdProperty, $selector.automationId))
    }
    if ($selector.role) {
        $field = [Windows.Automation.ControlType].GetField($selector.role)
        if ($null -eq $field -or $field.FieldType -ne [Windows.Automation.ControlType]) { throw 'Unknown Windows control role.' }
        $conditions.Add([Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::ControlTypeProperty, $field.GetValue($null)))
    }
    return [Windows.Automation.AndCondition]::new($conditions.ToArray())
}

function Invoke-UiaRequest($request) {
    $window = [UiaWindow]::GetForegroundWindow()
    if ($window -eq [IntPtr]::Zero) { throw 'No foreground window.' }
    if ($null -ne $request._checkedWindow -and $window.ToInt64() -ne $request._checkedWindow) {
        throw 'Foreground window changed after the precondition check.'
    }
    $root = [Windows.Automation.AutomationElement]::FromHandle($window)
    $walker = [Windows.Automation.TreeWalker]::ControlViewWalker
    $patterns = @{
        invoke = [Windows.Automation.InvokePattern]::Pattern
        set_value = [Windows.Automation.ValuePattern]::Pattern
        select = [Windows.Automation.SelectionItemPattern]::Pattern
        toggle = [Windows.Automation.TogglePattern]::Pattern
        expand = [Windows.Automation.ExpandCollapsePattern]::Pattern
        collapse = [Windows.Automation.ExpandCollapsePattern]::Pattern
        scroll_into_view = [Windows.Automation.ScrollItemPattern]::Pattern
    }

    if ($request.action -eq 'nearby') {
        $node = if ($null -ne $request.x) {
            [Windows.Automation.AutomationElement]::FromPoint([Windows.Point]::new($request.x, $request.y))
        } else { [Windows.Automation.AutomationElement]::FocusedElement }
        if ($null -eq $node) { $node = $root }
        $near = [Collections.Generic.List[object]]::new()
        for ($i = 0; $null -ne $node -and $i -lt 3; $i++) {
            $current = $node.Current
            $near.Add(@{ role = $current.ControlType.ProgrammaticName.Replace('ControlType.', '')
                         name = (Limit-UiaText ([string]$current.Name))
                         automationId = (Limit-UiaText ([string]$current.AutomationId))
                         focused = $current.HasKeyboardFocus })
            $node = $walker.GetParent($node)
        }
        return @{ source = 'uia'; nodes = @($near.ToArray()) }
    }
    if ($request.action -eq 'context') {
        if ($window.ToInt64() -ne $request.windowHandle) { throw 'Foreground window changed while observing.' }
        $focus = $null
        try {
            $focused = [Windows.Automation.AutomationElement]::FocusedElement
            if ($null -ne $focused) {
                $current = $focused.Current
                $focus = @{
                    role = $current.ControlType.ProgrammaticName.Replace('ControlType.', '')
                    name = (Limit-UiaText ([string]$current.Name))
                    automationId = (Limit-UiaText ([string]$current.AutomationId))
                }
            }
        } catch [Windows.Automation.ElementNotAvailableException] {}
        $values = @()
        foreach ($selector in $request.selectors) {
            $value = $null
            if (!$selector.window -or $root.Current.Name -ceq $selector.window) {
                $matches = $root.FindAll([Windows.Automation.TreeScope]::Subtree, (New-UiaCondition $selector))
                if ($matches.Count -eq 1 -and !$matches[0].Current.IsPassword) {
                    $control = $matches[0]
                    $pattern = $null
                    if ($control.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern, [ref]$pattern)) {
                        $value = Limit-UiaText ([string]$pattern.Current.Value)
                    } elseif ($control.TryGetCurrentPattern([Windows.Automation.TextPattern]::Pattern, [ref]$pattern)) {
                        $value = Limit-UiaText ($pattern.DocumentRange.GetText(241))
                    } else {
                        $value = Limit-UiaText ([string]$control.Current.Name)
                    }
                }
            }
            $values += ,$value
        }
        if ($window -ne [UiaWindow]::GetForegroundWindow()) { throw 'Foreground window changed while observing.' }
        return @{ focus = $focus; values = $values }
    }
    if ($request.action -eq 'point_click') {
        $node = [Windows.Automation.AutomationElement]::FromPoint([Windows.Point]::new($request.x, $request.y))
        $target = $null
        $method = $null
        $pattern = $null
        $rootId = $root.GetRuntimeId() -join ','
        $inside = $false
        for ($depth = 0; $null -ne $node -and $depth -lt 32; $depth++) {
            if (($node.GetRuntimeId() -join ',') -eq $rootId) {
                $inside = $true
                break
            }
            if ($null -eq $target) {
                foreach ($candidate in @('invoke', 'toggle', 'select')) {
                    if ($node.TryGetCurrentPattern($patterns[$candidate], [ref]$pattern)) {
                        $target = $node
                        $method = $candidate
                        break
                    }
                }
            }
            $node = $walker.GetParent($node)
        }
        if (!$inside -or $window -ne [UiaWindow]::GetForegroundWindow()) {
            throw 'The point is outside the current foreground window.'
        }
        if ($null -eq $target -or !$target.Current.IsEnabled) {
            throw 'No enabled control at this point supports an independent click.'
        }
        $script:DispatchStarted = $true
        switch ($method) {
            invoke { $pattern.Invoke() }
            toggle { $pattern.Toggle() }
            select { $pattern.Select() }
        }
        $result = @{ ok = $true; source = 'uia'; operation = $method; pointer = @($request.x, $request.y) }
    } elseif ($request.action -eq 'inspect') {
        $nodes = [Collections.Generic.List[object]]::new()
        $pending = [Collections.Generic.Queue[object]]::new()
        $pending.Enqueue(@{ element = $root; parent = -1; path = @() })
        $truncated = $false
        $visited = 0
        while ($pending.Count -and $visited -lt $request.maxNodes) {
            $item = $pending.Dequeue()
            $visited++
            $element = $item.element
            try {
                $current = $element.Current
                $name = [string]$current.Name
                $role = $current.ControlType.ProgrammaticName.Replace('ControlType.', '')
                $runtime = $element.GetRuntimeId() -join ','
                $automationId = [string]$current.AutomationId
                $supported = @($element.GetSupportedPatterns() | ForEach-Object Id)
                $operations = @($patterns.Keys | Sort-Object | Where-Object { $supported -contains $patterns[$_].Id })
                if ($current.IsKeyboardFocusable) { $operations += 'focus' }
                $node = @{
                    parent = $item.parent; path = $item.path; runtime = $runtime
                    role = $role; name = (Limit-UiaText $name)
                    automationId = (Limit-UiaText $automationId)
                    enabled = $current.IsEnabled; offscreen = $current.IsOffscreen
                    focused = $current.HasKeyboardFocus; operations = $operations
                }
                $parent = $nodes.Count
                $nodes.Add($node)
                $child = $walker.GetFirstChild($element)
                $index = 0
                while ($null -ne $child -and $visited + $pending.Count -lt $request.maxNodes) {
                    $pending.Enqueue(@{ element = $child; parent = $parent; path = @($item.path) + $index })
                    $index++
                    $child = $walker.GetNextSibling($child)
                }
                if ($null -ne $child) { $truncated = $true }
            } catch [Windows.Automation.ElementNotAvailableException] {
                $truncated = $true
            }
        }
        $result = @{ window = $window.ToInt64(); nodes = @($nodes.ToArray()); truncated = $truncated }
    } else {
        $selector = $request.selector
        if ($null -ne $selector) {
            if ($selector.window -and $root.Current.Name -cne $selector.window) { throw 'The foreground window does not match.' }
            $condition = New-UiaCondition $selector
            if ($request.action -eq 'wait_for') {
                $timer = [Diagnostics.Stopwatch]::StartNew()
                do {
                    if ($window -ne [UiaWindow]::GetForegroundWindow()) { throw 'Foreground window changed while waiting.' }
                    $matches = $root.FindAll([Windows.Automation.TreeScope]::Subtree, $condition)
                    $matchedCount = $matches.Count
                    if ($request.state -eq 'enabled') {
                        $matchedCount = 0
                        foreach ($match in $matches) {
                            if ($match.Current.IsEnabled) { $matchedCount++ }
                        }
                    }
                    if ($window -ne [UiaWindow]::GetForegroundWindow()) { throw 'Foreground window changed while waiting.' }
                    if ($null -eq $request.expectedCount -and $matches.Count -gt 1) { throw 'Multiple Windows controls match. Narrow the selector.' }
                    $expected = if ($null -eq $request.expectedCount) { 1 } else { $request.expectedCount }
                    if ($matchedCount -eq $expected -and $timer.ElapsedMilliseconds -lt $request.timeoutMs) {
                        $result = @{ ok = $true; source = 'uia'; state = $request.state; matchedCount = $matchedCount }
                        return $result
                    }
                    $remaining = $request.timeoutMs - $timer.ElapsedMilliseconds
                    if ($remaining -gt 0) { Start-Sleep -Milliseconds ([Math]::Min(100, $remaining)) }
                } while ($timer.ElapsedMilliseconds -lt $request.timeoutMs)
                throw 'Timed out waiting for a Windows control.'
            }
            $matches = $root.FindAll([Windows.Automation.TreeScope]::Subtree, $condition)
            if ($matches.Count -ne 1) { throw "Expected one Windows control, found $($matches.Count)." }
            $target = $matches[0]
        } else {
            if ($window.ToInt64() -ne $request.window) { throw 'Foreground window changed. Inspect it again.' }
            $target = $root
            foreach ($index in $request.path) {
                $target = $walker.GetFirstChild($target)
                for ($i = 0; $null -ne $target -and $i -lt $index; $i++) {
                    $target = $walker.GetNextSibling($target)
                }
                if ($null -eq $target) { throw 'Element changed. Inspect the window again.' }
            }
        }
        $current = $target.Current
        $name = [string]$current.Name
        $automationId = [string]$current.AutomationId
        if ($null -ne $selector) {
            if (($selector.name -and $name -cne $selector.name) -or
                ($selector.automationId -and $automationId -cne $selector.automationId) -or
                ($selector.role -and $current.ControlType.ProgrammaticName -cne "ControlType.$($selector.role)")) {
                throw 'The Windows control changed. Query it again.'
            }
        } elseif (($target.GetRuntimeId() -join ',') -cne $request.runtime -or
                $current.ControlType.ProgrammaticName -cne "ControlType.$($request.role)" -or
                (Limit-UiaText $name) -cne $request.name -or
                (Limit-UiaText $automationId) -cne $request.automationId) {
            throw 'Element changed. Inspect it again.'
        }
        if ($window -ne [UiaWindow]::GetForegroundWindow()) { throw 'Foreground window changed. Inspect it again.' }
        if (!$current.IsEnabled) { throw 'The element is disabled.' }
        $operation = $request.operation
        if (!$current.IsOffscreen) {
            $bounds = $current.BoundingRectangle
            if (!$bounds.IsEmpty -and $bounds.Width -gt 0 -and $bounds.Height -gt 0) {
                $position = @([int]($bounds.Left + $bounds.Width / 2), [int]($bounds.Top + $bounds.Height / 2))
                [Console]::WriteLine((@{ pointer = $position } | ConvertTo-Json -Compress))
            }
        }
        if ($operation -eq 'focus') {
            $script:DispatchStarted = $true
            $target.SetFocus()
        } else {
            $pattern = $null
            if (!$target.TryGetCurrentPattern($patterns[$operation], [ref]$pattern)) { throw 'The element does not support this operation.' }
            if ($operation -eq 'set_value' -and $pattern.Current.IsReadOnly) { throw 'The element is read-only.' }
            $script:DispatchStarted = $true
            switch ($operation) {
                invoke { $pattern.Invoke() }
                set_value { $pattern.SetValue([string]$request.text) }
                select { $pattern.Select() }
                toggle { $pattern.Toggle() }
                expand { $pattern.Expand() }
                collapse { $pattern.Collapse() }
                scroll_into_view { $pattern.ScrollIntoView() }
            }
        }
        $result = @{ ok = $true; operation = $operation }
    }
    return $result
}

while ($null -ne ($line = [Console]::In.ReadLine())) {
    $script:DispatchStarted = $false
    try {
        $result = Invoke-UiaRequest ($line | ConvertFrom-Json)
        [Console]::WriteLine(($result | ConvertTo-Json -Compress -Depth 8))
    } catch {
        [Console]::WriteLine((@{ error = $_.Exception.Message; dispatchStarted = $script:DispatchStarted } | ConvertTo-Json -Compress))
    }
}
