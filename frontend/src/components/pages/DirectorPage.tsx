import { useEffect, useRef, useState } from "react";
import { ArrowUp, Clapperboard, PanelRightClose } from "lucide-react";
import { StreamMarkdown } from "@/components/copilot/StreamMarkdown";
import { Button } from "@/components/ui/button";
import { getAuthHeader } from "@/utils/auth";
import { ROUTE_APP_PROJECTS } from "@/app-routes";

interface RuleRead { id: number; path: string; source: string; success: boolean; reason: string; read_at: string }
type Engine = "codex" | "grok";
const engineLabel = { codex: "Codex", grok: "Grok" };
interface Turn { engine?: Engine; reads?: RuleRead[]; id: number; prompt: string; status: "running" | "completed" | "failed"; answer: string }
interface Status { grok_available?: boolean; connected: boolean; busy: boolean; turns: Turn[] }

async function request(endpoint: string, init: RequestInit = {}) {
  const response = await fetch(endpoint, {
    ...init, cache: "no-store", headers: { Authorization: getAuthHeader() ?? "", "Content-Type": "application/json" },
  });
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "请求失败，请重试。");
  return data;
}

export function DirectorPage({ scene, onClose }: { scene?: { id: string; project?: string; label: string; prompt: string }; onClose?: () => void } = {}) {
  const [engine, setEngine] = useState<Engine>(() => localStorage.getItem("director.engine") === "grok" ? "grok" : "codex");
  const [prompt, setPrompt] = useState("");
  const endpoint = "/api/v1/director?" + new URLSearchParams({project: scene?.project ?? "", scene: scene?.id ?? ""});
  const version = useRef(0);
  const [status, setStatus] = useState<Status | null>(null);
  const ready = engine === "codex" ? status?.connected : status?.grok_available;
  const [error, setError] = useState("");
  const [sending, setSending] = useState(false);
  const closeButton = useRef<HTMLButtonElement>(null);
  useEffect(() => { closeButton.current?.focus({ preventScroll: true }); }, []);
  const confirmation = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const current = version.current;
        const data = await request(endpoint);
        if (live && current === version.current) setStatus(data);
      } catch (cause) {
        if (live) setError(String(cause));
      } finally {
        if (live) timer = setTimeout(poll, 2500);
      }
    }
    void poll();
    return () => { live = false; clearTimeout(timer); };
  }, [endpoint]);
  const history = useRef<HTMLDivElement>(null);
  const messages = useRef<HTMLDivElement>(null);
  const followLatest = useRef(true);
  useEffect(() => {
    const viewport = history.current;
    const content = messages.current;
    if (!viewport || !content) return;
    const observer = new ResizeObserver(() => {
      if (followLatest.current) viewport.scrollTop = viewport.scrollHeight;
    });
    observer.observe(content);
    observer.observe(viewport);
    return () => observer.disconnect();
  }, []);
  async function submit() {
    confirmation.current?.close();
    setSending(true);
    setError("");
    try {
      const message = prompt.trim() || "请根据本场素材生成导演提示词。";
      const result = await request("/api/v1/director", { method: "POST", body: JSON.stringify({
        engine, prompt: message, material: scene?.prompt ?? "", project: scene?.project ?? "", scene: scene?.id ?? "",
        after: status?.turns.at(-1)?.id ?? 0,
      }) });
      followLatest.current = true;
      version.current++;
      setStatus(old => old && ({ ...old, busy: true, turns: [...old.turns.filter(t => t.id !== result.id), {id: result.id, engine, prompt: message, answer: "", status: "running"}] }));
      setPrompt("");
    } catch (cause) { setError(String(cause)); }
    finally { setSending(false); }
  }
  return <section className={`flex min-h-0 flex-col overflow-hidden bg-background ${scene ? "h-full" : "mx-auto h-dvh max-w-4xl border-x"}`}>
    <header className="flex shrink-0 items-center gap-2 border-b bg-card px-3 py-2">
      {onClose && <Button ref={closeButton} size="icon-sm" variant="ghost" onClick={onClose} aria-label="关闭导演助手"><PanelRightClose /></Button>}
      <div className="min-w-0 flex-1"><h1 className="text-sm font-semibold">导演助手</h1>
        {scene && <p title={scene.label} className="truncate text-xs text-muted-foreground">{scene.label}</p>}</div>
      {!scene && <a href={ROUTE_APP_PROJECTS} className="text-xs underline">项目大厅</a>}
      {engine === "codex" && status?.connected && <a href="https://chatgpt.com/settings/usage" className="text-xs text-muted-foreground underline">套餐用量</a>}
    </header>
    {scene && <details className="shrink-0 border-b bg-card px-4 py-1.5 text-xs"><summary className="cursor-pointer font-medium">本场素材</summary>
      <pre className="mt-2 max-h-[20dvh] overflow-auto whitespace-pre-wrap break-words">{scene.prompt}</pre></details>}
    <div ref={history} role="region" aria-label="对话记录" tabIndex={0}
      onScroll={e => { const el = e.currentTarget; followLatest.current = el.scrollHeight - el.clientHeight - el.scrollTop < 40; }}
      className="min-h-0 flex-1 overflow-y-auto overscroll-contain bg-muted/25 [scrollbar-gutter:stable]">
      <div ref={messages} className="space-y-6 px-4 py-5">
        {engine === "codex" && status && !status.connected && <section className="space-y-2 rounded-lg border bg-card p-3 text-sm">
          <h2 className="font-semibold">连接 ChatGPT 套餐</h2>
          <a className="underline" href="/connect-director.py" download>下载授权工具</a>
          <p>在本机下载目录运行 <code>python3 connect-director.py</code>（Windows 使用 <code>py connect-director.py</code>），按提示通过 SSH 连接 VPS 并授权。</p>
        </section>}
        {engine === "grok" && status && !ready && <p>Grok 尚未连接，请检查 VPS 上的 Grok 登录。</p>}
        {ready && status && !status.turns.length && <p className="text-center text-sm text-muted-foreground">暂无对话</p>}
        {status?.turns.map(turn => <article key={turn.id} className="space-y-4">
          <div className="ml-auto flex max-w-[88%] flex-col items-end gap-1">
            <h3 className="text-xs font-medium text-muted-foreground">你</h3>
            <p className="rounded-2xl rounded-tr-sm bg-primary px-3 py-2 text-sm whitespace-pre-wrap break-words text-primary-foreground">{turn.prompt}</p>
          </div>
          <div className="min-w-0 space-y-1.5">
            <h3 className="flex items-center gap-1.5 text-xs font-semibold"><Clapperboard aria-hidden className="size-4 text-primary" />导演助手 · {engineLabel[turn.engine ?? "codex"]}</h3>
            <div className="min-w-0 rounded-xl rounded-tl-sm border bg-card px-3 py-2 text-sm break-words">
              {turn.status === "completed" ? <StreamMarkdown content={turn.answer} /> :
                <p role="status" className={turn.status === "failed" ? "text-destructive" : "text-muted-foreground"}>{turn.status === "running" ? "正在处理…" : turn.answer}</p>}
            </div>
          </div>
          {!!turn.reads?.length && <details className="rounded-lg border bg-card px-3 py-2 text-xs">
            <summary className="cursor-pointer font-medium">本轮规则文件 · {turn.reads.length} 次读取</summary>
            <ol className="mt-2 divide-y">{turn.reads.map(read => <li key={read.id} className="space-y-1 py-2">
              <div className="flex flex-wrap gap-2"><span>{read.source === "entry" ? "入口加载" : "按需读取"}</span>
                <span className={read.success ? "text-muted-foreground" : "text-destructive"}>{read.success ? "成功" : "失败"}</span>
                <time dateTime={read.read_at} className="ml-auto text-muted-foreground">{new Date(read.read_at).toLocaleTimeString()}</time></div>
              <code className="break-all">{read.path || "未提供路径"}</code>{read.reason && <p>{read.reason}</p>}
            </li>)}</ol>
          </details>}
        </article>)}
      </div>
    </div>
    <footer className="shrink-0 space-y-1.5 border-t bg-card p-3">
      {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
      <label htmlFor="director-task" className="sr-only">{status?.turns.length ? "继续对话" : "导演要求"}</label>
      <div className="rounded-xl border bg-background p-2 focus-within:border-primary">
        <textarea id="director-task" rows={2} className="block w-full resize-none bg-transparent p-1 text-sm outline-none" value={prompt}
          placeholder={status?.turns.length ? "回复导演，或提出修改要求…" : "输入导演要求…"} onChange={e => setPrompt(e.target.value)} />
        <div className="flex items-center justify-end gap-2">
          <label className="mr-auto flex items-center gap-1 text-xs text-muted-foreground">引擎
            <select aria-label="导演助手引擎" className="rounded-md border bg-background px-1 py-1 text-foreground" value={engine}
              onChange={e => { const selected = e.target.value as Engine; setEngine(selected); localStorage.setItem("director.engine", selected); }}>
              <option value="codex">Codex</option><option value="grok">Grok</option>
            </select></label>
          {status?.busy && <span role="status" className="text-xs text-muted-foreground">任务处理中</span>}
          <Button size="sm" disabled={!ready || status?.busy || sending || (!prompt.trim() && (!!status?.turns.length || !scene))}
            onClick={() => confirmation.current?.showModal()}><ArrowUp aria-hidden />{status?.turns.length ? "发送回复" : "生成导演提示词"}</Button>
        </div>
      </div>
    </footer>
    <dialog ref={confirmation} aria-labelledby="director-confirm" className="m-auto max-w-sm space-y-4 rounded-xl border bg-card p-6 text-foreground backdrop:bg-black/50">
      <h2 id="director-confirm" className="font-semibold">使用 {engineLabel[engine]} 生成？</h2>
      <p>将把本轮消息、当前素材和本场对话历史发送给 {engineLabel[engine]}，使用{engine === "codex" ? "工作台授权的 ChatGPT 套餐" : "VPS 已登录的 Grok 账号额度"}。</p>
      <div className="flex justify-end gap-2"><Button variant="outline" onClick={() => confirmation.current?.close()}>取消</Button>
        <Button onClick={() => void submit()}>确认发送</Button></div>
    </dialog>
  </section>;
}
