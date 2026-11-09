' Lance le serveur SpotMatt sans fenetre (appele par le protocole spotmatt://).
' Le serveur s'arrete tout seul 3 minutes apres la fermeture de la page.
Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
root = fso.GetParentFolderName(fso.GetParentFolderName(WScript.ScriptFullName))
sh.CurrentDirectory = root
sh.Run "cmd /c set SPOTMATT_IDLE_EXIT=180&& uv run --no-sync python server.py", 0, False
