# Page-turn model

This folder trains a small model that decides when the jam screen should turn the page. It is the learned version of **Follow me**. The app still uses the hand-tuned follower in `web/core/follow.ts`. Wiring the model into the player is a later change. This folder only trains, scores, and exports the network.

The model reads the microphone and the chord chart. Every tenth of a second it outputs the probability that the page should turn now. Charts are stored as scale degrees relative to the key the band is actually playing, so the same progression in G and in C is the same input. The capo is not applied. It only changes the shapes on screen.

There are older notebooks in this folder (`OslynMLv1.ipynb`, `dataMigrations/`). They are separate from this pipeline. Leave them on the Pipfile setup at the bottom of this file.

## What you need

- A MacBook Pro with Apple Silicon (this was written for an M4, Mac16,1, macOS 26). Training also runs on NVIDIA CUDA and on the CPU.
- A few GB free for PyTorch, and more for recordings. A few hundred takes of a few songs is on the order of a few GB of audio.
- The AWS profile that can **list** the recordings bucket. See [S3 access](#s3-access) before you spend time on credentials. Profile `a1` is the one the rest of this repo uses.
- `ffmpeg`, because each take is Opus audio in a `.webm` file.

Use a normal Apple Silicon terminal. An Intel (Rosetta) Python will install a PyTorch build with no MPS, and the GPU check below will say `False`.

## 1. Install Python and ffmpeg

Homebrew:

```bash
brew install python@3.12 ffmpeg
```

Or install [uv](https://docs.astral.sh/uv/), which can fetch Python for you:

```bash
brew install uv ffmpeg
```

## 2. Create the environment

From the repo:

```bash
cd ml
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -U pip
pip install -r requirements.txt
```

With uv, from `ml/`:

```bash
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r requirements.txt
```

Check that PyTorch sees the GPU. This should print a version and `mps True`:

```bash
python -c "import torch; print(torch.__version__); print('mps', torch.backends.mps.is_available())"
```

If it prints `mps False`:

1. Confirm the terminal is arm64: `python -c "import platform; print(platform.machine())"` should print `arm64`.
2. You are in the `ml/.venv` you just made (`which python` points inside `ml/.venv`).
3. Reinstall from this requirements file. Do not point pip at a CPU-only PyTorch index.

Run the tests. They use generated audio and do not touch S3:

```bash
pytest
```

Then run a two-epoch smoke training on generated audio. It writes a checkpoint and an ONNX file. On a CPU this is well under a minute. On the M4 it is a few seconds.

```bash
python -m turn.train --synthetic --device mps
```

You should see `device mps`, a parameter count (a couple of hundred thousand), two epoch lines, a scorecard, and `onnx exports/synthetic/turn_model.onnx`. The scorecard on this toy data will be poor. The point is that the whole path runs.

`--device cpu` is the same command if you want to compare. `--device auto` picks MPS, then CUDA, then CPU.

## Dashboard

With that virtualenv still active, from `ml/`:

```bash
python -m dashboard
```

Open http://127.0.0.1:8765. The process listens on 127.0.0.1 only. There is no password. Another machine on the network cannot connect, and it should stay that way. Do not put it behind a proxy.

The default port is 8765 (`python -m dashboard --port 8765`). Takes are written under `data/takes/` and indexed in `data/dataset.jsonl`, which is what training reads. Each job keeps its log, config, checkpoints, and scorecard under `runs/`. `data/` and `runs/` are gitignored.

Five screens:

- **Record.** Pick a song, or save one by pasting its song id, chord sheet, chart key, sounding key, and capo. Pages are split the same way as the player (chunks of two or three chord lines). Record the mic. Arrow keys and the on-screen buttons turn the page and are stored as `manual-correction`. Space, and Should turn now, store a `should-turn` and leave the page where it is. About every two minutes the take writes `part-NNNN.webm`, `part-NNNN.json`, and an updated `manifest.json` with `mode` `train`. That is the Train me layout. `turn.manifest` and `turn.export_data` read it with no conversion.
- **Import.** Choose an existing audio file for a song, play it, and tap the turns while it plays. Save writes one take in that same layout.
- **Library.** Each take shows duration, taps, key, capo, and source (mic, import, or the recorded mode). Recordings with no taps, or shorter than `min_duration_s`, are hidden here (a note says how many) and left on disk. Play it back with the turn marks on the timeline. Tag a take, or exclude it from `dataset.jsonl`. Hear the first eight seconds the way training would augment them: tempo, pitch, gain, EQ, and noise, with the knobs that were drawn. Upload the take to `follow-recordings/<songId>/<stamp>-<sessionId>/` with the AWS profile already on this Mac. **Refresh from S3** and **Export checked songs** both store a take at `data/takes/<songId>/<sessionId>/`. A take already on disk under either that name or the S3 folder name (`<stamp>-<sessionId>`) is skipped, and nothing local is deleted. If both folders are already there, the library and `dataset.jsonl` count the session once and keep the copy with more audio. `python -m turn.export_data --prune-duplicate-takes` prints the extra folders; add `--yes` to remove them. A profile without `s3:ListBucket` (the Amplify role) stops with the same AccessDenied explanation as the exporter. Bucket, profile, and region are saved in the browser as you edit them and filled in again on the next visit. Region is `us-east-1` until you set another one. Only one job runs at a time. The same listing is `python -m turn.export_data --refresh`.

With Library open and a bucket filled in, the desk lists `follow-recordings/` about every 30 seconds and downloads takes that are not already here. Refresh does that on demand. The line under the table says when the last sync finished. An AccessDenied error is shown once, and automatic syncing pauses until the bucket fields change or you press Refresh.

Delete asks for confirmation, copies that take's objects to `follow-recordings-trash/` (a jam folder is kept in the path), deletes the live objects, then removes the local folder. If S3 fails, the local folder stays. `data/deleted-takes.json` remembers the session so sync does not download it again. To put a take back:

```bash
python -m turn.export_data --restore-trash follow-recordings-trash/<songId>/<folder>/ \
  --bucket "$OSLYN_BUCKET" --profile a1
```

That only prints. Add `--yes` to copy the objects back to `follow-recordings/` and clear the local skip. To delete the trash itself:

```bash
python -m turn.export_data --empty-trash --bucket "$OSLYN_BUCKET" --profile a1 --yes
```

Without `--yes`, empty-trash prints the keys and deletes nothing.
- **Train.** Start train, evaluate, or ONNX export. Overrides are device, epochs, batch size, learning rate, and the holdout song. The log and the loss curve update while the job runs. Stop ends that process. Past jobs stay in the list with the config, checkpoints, and scorecard (matched, missed, false turns, median lead, mean score). Tick two of them to compare.
- **Try.** Pick a checkpoint or an ONNX file and a take. The turn probability is drawn over the chart, and the page can advance when the model crosses its threshold. Live mic does the same thing from the microphone. It keeps the last three minutes and runs on CPU.

Webm parts still need `ffmpeg`, same as training. A wav import plays without it. The synthetic checkbox on Train is `python -m turn.train --synthetic`: no recordings and no S3.

## 3. AWS credentials

The recordings are private to the account. This script uses the credentials already on the Mac. It does not embed keys.

```bash
brew install awscli
aws configure --profile a1
```

Use region `us-east-1`. Then:

```bash
export AWS_PROFILE=a1
```

The bucket name is the CloudFormation output `oslynstudio-S3Stack.bucketName`. If you have `web/cdk-outputs.json` from a deploy:

```bash
export OSLYN_BUCKET="$(python -c "import json; print(json.load(open('../web/cdk-outputs.json'))['oslynstudio-S3Stack']['bucketName'])")"
```

Otherwise:

```bash
aws cloudformation list-exports --region us-east-1 --profile a1 \
  --query "Exports[?Name=='oslynstudio-bucketName'].Value" --output text
```

The export name in the stack is `${name}-bucketName` with `name` of `oslynstudio`, so the export is `oslynstudio-bucketName`. Set `OSLYN_BUCKET` to that value.

## 4. Export takes for a song

Train me and Follow me both upload under:

```text
follow-recordings/<songId>/<timestamp>-<sessionId>/
follow-recordings/<songId>/<jamId>/<timestamp>-<sessionId>/
```

Each take has `manifest.json`, `part-0001.json`, `part-0001.webm`, then part 2, and so on. Pass every song id you want in one command so they land in one dataset:

```bash
python -m turn.export_data \
  --song-id 5618be0c-13c8-4ed3-8adf-bcba7ee88429 \
  --song-id <second-song-uuid> \
  --bucket "$OSLYN_BUCKET" \
  --profile a1 \
  --out data
```

That writes `data/dataset.jsonl` and `data/takes/...`. The jsonl is the index. Audio paths in it are relative to `data/`, which is what training and a later SageMaker job both read. Re-running with another song updates rows with the same take id and keeps the others.

`--mode train` keeps only Train me takes. The default keeps Train me and Follow me. Both have taps and audio. The chart on the manifest is the one that was on screen, already transposed into the sounding jam key (`key`). Capo is stored and ignored.

If you already have a take folder on disk (for example from `web/scripts/follow-fetch-recording.ts`):

```bash
python -m turn.export_data --from-dir /path/to/takes --out data
```

A single take whose prefix you already know does not need a bucket listing:

```bash
python -m turn.export_data \
  --prefix "follow-recordings/<songId>/<timestamp>-<sessionId>/" \
  --bucket "$OSLYN_BUCKET" \
  --profile a1 \
  --out data
```

### Charts

Training uses the chords stored on the take. That is the right chart: it matches the pages and the key that were recorded.

Two optional sources fill in a take that has no chords:

- A file `charts/<songId>.json` passed with `--charts charts`. Either `{ "chordSheet": "...", "chordSheetKey": "G" }` or `{ "chords": [ {"symbol": "G", "page": 0, "line": 0} ], "key": "G" }`.
- AppSync, the same `getSong` query the web app uses. It requires a user id, so it is not a public URL. Set these in the shell, do not put them in a file you commit:

```bash
export OSLYN_APPSYNC_ENDPOINT="https://<api-id>.appsync-api.us-east-1.amazonaws.com/graphql"
export OSLYN_APPSYNC_API_KEY="<existing key>"
export OSLYN_USER_ID="<your user id>"
```

`OSLYN_BAND_ID` is optional. If those three are unset, export still works from the manifest.

Symbols are converted to degrees with the same chromatic walk as `distanceFromKey` in `web/core/oslyn.ts`. A fetched sheet is transposed from `chordSheetKey` into the take's sounding key before that.

### What a recording actually contains

From `web/app/(player)/follow/chunkTake.ts`, `web/core/takeManifest.ts`, and `web/core/follow.ts`:

- Train me (`mode: "train"`) records the mic and page taps. It does not run the score follower, so part JSON often has events and no chroma frames. Follow me records frames as well. This model uses the audio, not the saved chroma.
- About every two minutes the browser uploads `part-NNNN.webm`, `part-NNNN.json`, and an updated `manifest.json`. Each webm is its own recording. They are placed on the take using `chunk.start` / `chunk.end`. They are not one long file glued end to end.
- `t` on an event is milliseconds from the start of the take. It is already on the same clock as `chunk.start`. The exporter does not add `chunk.start` to tap times.
- Space is a `should-turn` mark. The page stays put. Arrow keys and the on-screen taps are `manual-correction` with `direction` `next` or `prev`, plus `pageBefore` and `pageAfter`.
- A next that is undone by a prev within 3 seconds is a slip and is not a label. An automatic turn undone within 8 seconds is not a label. A Space mark and the same next within 4 seconds count once. Those rules match the fixture scorecard.

The older files in `web/core/follow-fixtures` are chroma replays for the hand-tuned follower. Many of them have no audio, so they cannot train this model.

## 5. Train

```bash
python -m turn.train --config config/default.yaml --data data --device auto
```

Hold out every take of one song, so the score is not just the songs the model memorized:

```bash
python -m turn.train --data data --device mps --holdout-song <song-uuid>
```

With no `--holdout-song`, training keeps out enough whole songs to cover about 15% of the takes (`holdout_fraction` in the config). One song in the dataset falls back to holding out some of its takes.

Checkpoints:

- `checkpoints/last.pt` is the newest epoch.
- `checkpoints/best.pt` is the epoch with the highest mean holdout score.
- `checkpoints/scorecard.json` is the last holdout scorecard.

Useful overrides: `--epochs 30 --batch-size 16 --lr 0.001`. Anything you leave off comes from `config/default.yaml`.

The first epoch builds a small waveform cache under `data/cache/`. Later epochs reuse it. Augmentation (noise, tempo, pitch, gain, EQ) is applied to each short window, not saved to disk.

### How long it takes

Rough times for a few hundred takes (about 100 per song, 3 or 4 songs), on an M4, after the cache exists:

| Step | Time |
| --- | --- |
| `pip install` | 5–15 minutes, mostly PyTorch |
| Exporting a few hundred takes | a few minutes if listing works, mostly the download |
| First pass over the audio | a few minutes to decode webm and cache waveforms |
| One epoch | well under a few minutes. The network is about 200k parameters |
| 30 epochs | on the order of 10–30 minutes |
| CPU instead of MPS | several times slower |
| ONNX export | a few seconds |

These are bounds, not a promise. A take that is missing `ffmpeg` stops that file with an error that names the file.

## 6. Evaluate

The scorecard uses the same rules as `scoreSession` in `web/core/follow.ts`.

- **matched**: a predicted turn within 5 seconds of an expected tap.
- **missed**: an expected tap with no prediction in that window.
- **false_turns**: predictions that did not match a tap.
- **median_delta_sec**: median of (prediction − tap), in seconds. Negative means the model was early. This is the same sign as the follower's `deltaSec`.
- **median_lead_sec**: how far ahead of the tap the model was. Positive means it led the player.
- **mean_score**: the follower's 0–1 score (miss costs 0.4, timing up to 0.3, each false turn 0.25, capped), averaged over takes. Averaged, because pooling hundreds of taps into one score would clamp at zero.

```bash
python -m turn.evaluate --data data --checkpoint checkpoints/best.pt --holdout-song <song-uuid>
```

`--all` scores every take, including ones the model trained on. Omit `--holdout-song` and the command uses the holdout saved in the checkpoint.

At score time the model is shown the page the player was actually on, plus the next page. That matches the app: the app already knows the current page and only needs to know when to turn. Threshold and cooldown live in the config (`threshold`, `cooldown_ms`). A peak above the threshold, then 2.5 seconds of silence, counts as one turn.

## 7. Export ONNX

```bash
python -m turn.export_onnx --checkpoint checkpoints/best.pt --out exports/turn_model.onnx
```

This writes `exports/turn_model.onnx` and `exports/turn_model.vocab.json`. The graph is float32, opset 17, and uses ordinary ops (convolution, GRU, embedding, matmul, softmax, sigmoid). The file is about 1 MB. `onnxruntime-web` and `onnxruntime-react-native` can load that. The graph does not include the mel frontend, so the runtime does not need an STFT operator.

### What the app has to do later

This pull request does not call the model from Follow me. A later change needs to:

1. Load `turn_model.onnx`.
2. Capture mono audio at 16 kHz.
3. Every 100 ms, compute one log-mel frame and append it. Use the constants in the vocab file: FFT size 2048, 64 mel bins, HTK mel from 60 Hz to 7600 Hz, Hann window, natural log of mel power plus `1e-6`. Frame `i` is centered at `i * 100` ms. `turn/audio.py` is the reference implementation (`mel_filterbank`, `log_mel`).
4. Encode the current page and the next page with `turn/chords.py` (degrees from the sounding jam key, a line-break token between lines, a page token between the two pages). Pad to `chart_len` (64). Token ids are in the vocab file.
5. Run the session with inputs `mel` `[1, time, 64]`, `chart` `[1, 64]` int64, `chart_mask` `[1, 64]`, and `h0` `[1, 1, hidden]`. The first call can pass zeros for `h0`.
6. Read `turn`, a probability per frame, and `hn`, the GRU state to pass back next time. A page is only a few hundred frames, so the app can also resend the current page's frames with a zero state instead of streaming.
7. Turn the page when the probability peaks above `threshold` and `cooldown_ms` has passed since the last turn. Then swap the chart tokens to the new current page and the page after it.

## Labels, audio, and augmentation

Labels are a soft bump around each expected tap, not a single 1 on one frame. The bump runs from 700 ms before the tap to 250 ms after it, and it peaks 150 ms before the tap, so a slightly early turn is a full hit.

Augmentation, on by default:

- Background noise at a random signal-to-noise ratio, white or pink.
- Tempo stretch about ±8%, with the taps moved to stay on the audio.
- Pitch shift of a couple of semitones. The chart symbols and the reference key move by the same amount, so the degree tokens stay the same and still describe what the shifted audio is playing.
- Gain, a gentle tilt EQ, and a high-pass, standing in for level and mic coloration.

## Config

`config/default.yaml` is the whole knobs list: sample rate, mel sizes, model width, window length, label shape, optimizer, threshold, and augmentation ranges. The network stays under a megabyte of weights at the default width (`hidden: 96`).

`min_taps` (default 1) and `min_duration_s` (default 30) leave a recording out of `dataset.jsonl`, training, and holdout scoring when it has no page-turn taps or its timeline is shorter than that many seconds. The files stay on disk and in S3. Training and evaluate print a line such as `skipped 4 takes: 3 no taps, 2 too short`. The library hides those takes and can note how many are hidden. The synthetic smoke run is not filtered; those takes are four seconds long on purpose.

## Later, on SageMaker

No stack in this repo runs this job. When you want a GPU in the account, point the PyTorch estimator at this directory. Upload the exported dataset (the `data/` folder: `dataset.jsonl` plus `takes/`) as the training channel. Paths in the jsonl are relative, so they resolve inside the channel.

```python
from sagemaker.pytorch import PyTorch

estimator = PyTorch(
    entry_point="train.py",
    source_dir="ml",
    role=role,
    instance_type="ml.g4dn.xlarge",
    instance_count=1,
    framework_version="2.4",
    py_version="py311",
    hyperparameters={
        "epochs": 30,
        "config": "config/default.yaml",
    },
)
estimator.fit({"training": "s3://YOUR_BUCKET/turn-dataset/"})
```

`train.py` is the same script as `python -m turn.train`. If `--data` is omitted and `SM_CHANNEL_TRAINING` is set, it reads that directory. If `--checkpoint-dir` is omitted and `SM_MODEL_DIR` is set, checkpoints and the scorecard go there. The waveform cache is written under the model dir, because the training channel is read-only. Do not add a CDK stack for this until you actually want the job.

## S3 access

Listing `follow-recordings/<songId>/` needs `s3:ListBucket` on the bucket and `s3:GetObject` on the objects. The Amplify compute role in `aws/stacks/amplify-compute-role-stack.ts` only allows `s3:PutObject` on `follow-recordings/*`. Listing with that role returns **AccessDenied**. That is the same failure as listing the prefix with credentials that cannot list the bucket.

The bucket itself is created with public read (`publicReadAccess` in `aws/stacks/s3-stack.ts`). Public read allows GetObject of a key you already know. It does not allow listing. So:

- Discovering every take for a song requires a principal with `s3:ListBucket`. The admin profile `a1` is the one to try. If that profile's user also lacks ListBucket, export fails with the same AccessDenied and tells you so.
- If you already know the take prefix, `--prefix ...` downloads `manifest.json` and the parts without listing. If the signed GetObject is denied, the script tries the public HTTPS URL for that key.
- This environment had no AWS credentials and no `cdk-outputs.json` (it is gitignored), so the live prefix was not listed from here.

`data/`, `checkpoints/`, and `exports/` are gitignored. Do not commit audio or weights.

## Tests

```bash
cd ml
source .venv/bin/activate
pytest
```

`pytest` does not talk to S3. It checks degree encoding, the tap rules, soft labels, augmentation, mel shapes, a local dataset build, model shapes, the scorecard, a small ONNX round trip, and the dashboard: take files that `turn.manifest` can read, and starting and stopping a job.

## Older notebooks

The notebooks in this folder are the previous experiments. They still use Pipfile:

```bash
pipenv install jupyterlab
pipenv shell
jupyter lab
```

That environment is not the one this page-turn pipeline uses.
