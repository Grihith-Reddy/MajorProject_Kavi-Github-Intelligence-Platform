import type { ChatMode } from './chatService'
import { API_BASE_URL } from './apiClient'

export interface AgentTraceStep {
  id: string
  tool: string
  label: string
  status: 'running' | 'done' | 'error'
  summary?: string
}

export interface ChatStreamHandlers {
  onMeta?: (data: { conversation?: { id: string } | null; mode?: ChatMode }) => void
  onStep?: (step: AgentTraceStep) => void
  onNote?: (text: string) => void
  onToken?: (text: string) => void
  onLegacy?: (data: Record<string, unknown>) => void
  onDone?: (data: Record<string, unknown>) => void
  onError?: (message: string) => void
}

interface StreamRequest {
  repoId: string
  query: string
  mode: ChatMode
  conversationId?: string | null
  asOf?: string | null
  getToken: () => Promise<string | undefined>
  signal?: AbortSignal
}


/**
 * POST /chat/stream and dispatch Server-Sent Events as they arrive.
 * Resolves when the stream ends; rejects if the request cannot be started.
 * The server already falls back to the classic answer inside the stream.
 */
/** The stream was refused before it opened (429 busy or rate-limited, 4xx/5xx), with the server's message. */
export class StreamHttpError extends Error {
  readonly status: number
  readonly detail: string | null
  /** Machine-readable reason, e.g. 'rate_limited' from the per-IP limit. */
  readonly code: string | null

  constructor(status: number, detail: string | null, code: string | null = null) {
    super(detail || `Streaming chat unavailable (HTTP ${status})`)
    this.name = 'StreamHttpError'
    this.status = status
    this.detail = detail
    this.code = code
  }
}

export async function streamChat(request: StreamRequest, handlers: ChatStreamHandlers): Promise<void> {
  const token = await request.getToken()
  const response = await fetch(`${API_BASE_URL}/chat/stream`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify({
      repo_id: request.repoId,
      query: request.query,
      mode: request.mode,
      conversation_id: request.conversationId ?? undefined,
      as_of: request.asOf || undefined,
    }),
    signal: request.signal,
  })

  if (!response.ok || !response.body) {
    let detail: string | null = null
    let code: string | null = null
    try {
      const body = (await response.json()) as { detail?: unknown; code?: unknown }
      if (typeof body?.detail === 'string') detail = body.detail
      if (typeof body?.code === 'string') code = body.code
    } catch {
      // not JSON: keep the generic message
    }
    throw new StreamHttpError(response.status, detail, code)
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''

  const dispatch = (rawEvent: string) => {
    let eventName = 'message'
    const dataLines: string[] = []
    for (const line of rawEvent.split('\n')) {
      if (line.startsWith('event:')) eventName = line.slice(6).trim()
      else if (line.startsWith('data:')) dataLines.push(line.slice(5).trimStart())
    }
    if (!dataLines.length) return
    let data: Record<string, unknown>
    try {
      data = JSON.parse(dataLines.join('\n'))
    } catch {
      return
    }
    switch (eventName) {
      case 'meta': {
        const conversation = data.conversation as { id?: unknown } | null | undefined
        handlers.onMeta?.({
          conversation: conversation && typeof conversation.id === 'string' ? { id: conversation.id } : null,
          mode: data.mode === 'repo_overview' ? 'repo_overview' : 'default',
        })
        break
      }
      case 'step':
        // Only well-formed steps reach the trace UI.
        if (typeof data.id === 'string' && typeof data.tool === 'string') handlers.onStep?.(data as unknown as AgentTraceStep)
        break
      case 'note': handlers.onNote?.(String(data.text ?? '')); break
      case 'token': handlers.onToken?.(String(data.text ?? '')); break
      case 'legacy': handlers.onLegacy?.(data); break
      case 'done': handlers.onDone?.(data); break
      case 'error': handlers.onError?.(String(data.message ?? 'Something went wrong.')); break
      default: break
    }
  }

  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n')
    let boundary = buffer.indexOf('\n\n')
    while (boundary !== -1) {
      dispatch(buffer.slice(0, boundary))
      buffer = buffer.slice(boundary + 2)
      boundary = buffer.indexOf('\n\n')
    }
  }
  if (buffer.trim()) dispatch(buffer)
}
