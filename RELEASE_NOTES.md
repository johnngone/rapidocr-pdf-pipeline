Fix shared-folder write permissions for newly created OCR output. The image now defaults to `UMASK=0002`, matching its default Unraid identity (`PUID=99`, `PGID=100`). Group members can modify new files and directories. The entrypoint fallback uses the same default; explicit `UMASK` overrides remain supported.

Update and recreate the container to apply the new image default. Existing installations do not need a template change unless they explicitly set `UMASK=0022`.

Existing files retain their permissions. On Unraid, repair the output folder once from the terminal (adjust the path to your output folder):

```sh
find /mnt/user/rapidocr/output -type d -exec chmod g+rwx {} +
find /mnt/user/rapidocr/output -type f -exec chmod g+w {} +
```

The container does not recursively change ownership or permissions at startup.

Pull `ghcr.io/johnngone/rapidocr-pdf-pipeline:0.5.14` after publishing completes.
