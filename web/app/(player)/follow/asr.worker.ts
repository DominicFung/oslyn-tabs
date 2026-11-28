type AsrPipeline = (audio: Float32Array) => Promise<{ text?: string }>

type Transformers = {
  pipeline: (task: string, model: string, opts?: { device?: string, dtype?: string }) => Promise<AsrPipeline>
  env: { allowLocalModels: boolean, useBrowserCache: boolean }
}

const TINY = 'onnx-community/moonshine-tiny-ONNX'
const BASE = 'onnx-community/moonshine-base-ONNX'

let transcriber: AsrPipeline | null = null
let busy = false

async function load(model: string): Promise<{ pipeline: AsrPipeline, backend: string }> {
  const mod = await import('@huggingface/transformers') as unknown as Transformers
  mod.env.allowLocalModels = false
  mod.env.useBrowserCache = true
  const id = model === 'base' ? BASE : TINY
  try {
    const pipeline = await mod.pipeline('automatic-speech-recognition', id, { device: 'webgpu', dtype: 'q4' })
    return { pipeline, backend: 'webgpu' }
  } catch {
    const pipeline = await mod.pipeline('automatic-speech-recognition', id, { device: 'wasm', dtype: 'q8' })
    return { pipeline, backend: 'wasm' }
  }
}

self.onmessage = (event: MessageEvent) => {
  const data = event.data as { type?: string, model?: string, samples?: Float32Array, t?: number }
  if (data.type === 'start') {
    load(data.model || 'tiny').then((loaded) => {
      transcriber = loaded.pipeline
      self.postMessage({ type: 'status', status: 'ready', backend: loaded.backend })
    }).catch((error: unknown) => {
      const message = error instanceof Error ? error.message : 'speech model failed'
      self.postMessage({ type: 'status', status: 'error', backend: 'failed', message })
    })
    return
  }
  if (data.type !== 'audio' || !transcriber || busy || !data.samples) return
  busy = true
  const end = data.t || 0
  transcriber(data.samples).then((result) => {
    busy = false
    self.postMessage({ type: 'transcript', t: end, text: result.text || '' })
  }).catch(() => {
    busy = false
    self.postMessage({ type: 'transcript', t: end, text: '' })
  })
}
