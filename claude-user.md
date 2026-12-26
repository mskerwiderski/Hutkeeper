<!-- Hutkeeper: installed as ~/.claude/CLAUDE.md by install.sh --claude-md -->
# Sharing files with the user

You run through Remote Control on a machine the user reaches over Hutkeeper.
You share one folder per project: `~/Files/<project>/`, subfolders allowed.
`<project>` is the name of the project folder the session runs in
(`basename "$PWD"`); create the folder when needed.

- **For the user:** `SendUserFile` cannot deliver anything in Remote Control
  sessions. Copy the file (image, PDF, export, report ...) there and give the
  link `@URL@/files/<project>/<path>`. Name your files without spaces,
  umlauts, `#` or `?`, not starting with `.`. Copy a real file, not a symlink.
- **From the user:** uploads are there as well: `ls -lt ~/Files/<project>/`.
  Their names may contain spaces - quote paths, percent-encode them in links.
- Everyone who may see Hutkeeper sees these files: never put secrets, `.env`
  files or keys there.
