import { useEffect, useState } from 'react'

type Request<T> = (signal: AbortSignal) => Promise<T>
type Result<T> = { request: Request<T>; attempt: number; data?: T; error?: string }

/** 调用方用 useCallback 绑定查询条件。条件或重试次数变动的当次渲染即隐藏旧结果。 */
export function useLatestRequest<T>(request: Request<T>) {
  const [attempt, setAttempt] = useState(0)
  const [result, setResult] = useState<Result<T>>()
  const current = result?.request === request && result.attempt === attempt ? result : undefined

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    // 同一轮渲染中已被清理的请求无需发出，包含开发模式下的首次挂载检查。
    async function load() {
      await Promise.resolve()
      if (signal.aborted) return
      try {
        const data = await request(signal)
        if (!signal.aborted) setResult({ request, attempt, data })
      } catch (err: unknown) {
        if (!signal.aborted) setResult({ request, attempt, error: err instanceof Error ? err.message : String(err) })
      }
    }
    void load()
    return () => controller.abort()
  }, [request, attempt])

  return { loading: !current, data: current?.data, error: current?.error, retry: () => setAttempt((n) => n + 1) }
}
