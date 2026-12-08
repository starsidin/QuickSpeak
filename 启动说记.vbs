Set WshShell = CreateObject("WScript.Shell")
Set FSO = CreateObject("Scripting.FileSystemObject")
BaseDir = FSO.GetParentFolderName(WScript.ScriptFullName)
PythonW = BaseDir & "\.venv\Scripts\pythonw.exe"
AppEntry = BaseDir & "\app\main.py"

If Not FSO.FileExists(PythonW) Then
    PythonW = "pythonw.exe"
End If

WshShell.CurrentDirectory = BaseDir
WshShell.Run """" & PythonW & """ """ & AppEntry & """", 0, False
