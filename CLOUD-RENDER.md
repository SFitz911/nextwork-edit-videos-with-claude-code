# Cloud render (GitHub Actions)

The workflow `.github/workflows/render.yml` builds `edits/meir-short/render.mp4` on a GitHub-hosted Ubuntu runner, so you don't need ffmpeg on your own machine. It runs on every push to `main`, and you can also start it by hand.

The runner installs ffmpeg with apt, runs `python3 tools/edit.py meir-short`, and uploads the result as a workflow artifact named `render`. The artifact is kept for 30 days.

The repo needs `raw/`, `words/`, `taste/`, `profile/` and `tools/` committed. The script reads all five, and `profile/` is easy to forget. Rendered `edits/` output is not committed and does not need to be.

## Start a render

```sh
gh workflow run render.yml
```

Pushing to `main` also starts one automatically.

## Watch it

```sh
gh run watch
```

Run this with no arguments to pick the latest run, or pass a run ID from `gh run list --workflow render.yml`.

## Download the render

```sh
gh run download --name render
```

This puts `render.mp4` in the current folder. To choose the folder, add `--dir <folder>`. To pick a specific run, pass its ID as the first argument, e.g. `gh run download <run-id> --name render`.
