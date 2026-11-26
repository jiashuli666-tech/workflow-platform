' 工作流总控台 · 后台启动（无窗口）
' 改进：不再硬编码 Python 路径。按以下顺序探测 pythonw.exe：
'   1) 环境变量 WORKFLOW_PYTHON（可用它指向任意 Python 解释器）
'   2) 脚本同目录下的 pythonw.exe / python.exe
'   3) PATH 中的 pythonw
'   4) 本机 Python312 常见安装位置（回退）
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
base = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = base

Function FileExists(p)
  FileExists = (Len(p) > 0) And fso.FileExists(p)
End Function

Function WhereIs(name)
  Dim p, f
  WhereIs = ""
  p = shell.ExpandEnvironmentStrings("%PATH%")
  For Each f In Split(p, ";")
    If Len(f) > 0 Then
      If FileExists(fso.BuildPath(f, name)) Then
        WhereIs = fso.BuildPath(f, name)
        Exit Function
      End If
    End If
  Next
End Function

py = ""
' 1) 环境变量指定
If Len(shell.ExpandEnvironmentStrings("%WORKFLOW_PYTHON%")) > 0 Then
  If FileExists(shell.ExpandEnvironmentStrings("%WORKFLOW_PYTHON%")) Then
    py = shell.ExpandEnvironmentStrings("%WORKFLOW_PYTHON%")
  End If
End If
' 2) 同目录
If py = "" And FileExists(fso.BuildPath(base, "pythonw.exe")) Then py = fso.BuildPath(base, "pythonw.exe")
If py = "" And FileExists(fso.BuildPath(base, "python.exe")) Then py = fso.BuildPath(base, "python.exe")
' 3) PATH
If py = "" Then py = WhereIs("pythonw.exe")
If py = "" Then py = WhereIs("python.exe")
' 4) 回退当前用户的 Python312
If py = "" Then
  userPy = shell.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\Programs\Python\Python312\pythonw.exe"
  If FileExists(userPy) Then py = userPy
End If
If py = "" Then
  msgbox "没有找到 Python。请安装 Python 3.10+ 并勾选 Add Python to PATH，或设置环境变量 WORKFLOW_PYTHON 指向 pythonw.exe。", 16, "工作流总控台"
  WScript.Quit 1
End If

shell.Run """" & py & """ """ & base & "\start_background.py""", 0, True
