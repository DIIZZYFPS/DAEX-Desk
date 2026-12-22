// Cross-platform TUI binary build: mark other OS/arch/libc @opentui/core-* native packages as external.
import { existsSync } from "node:fs"
import { join } from "node:path"

const TARGETS = [
  "linux-x64",
  "linux-x64-musl",
  "linux-arm64",
  "linux-arm64-musl",
  "darwin-x64",
  "darwin-arm64",
  "win32-x64",
  "win32-arm64",
]
const host = `${process.platform}-${process.arch}`
const installed = TARGETS.filter((t) => existsSync(join(import.meta.dir, "node_modules", `@opentui/core-${t}`)))
const keep = installed.length ? installed : [host]
const externals = TARGETS.filter((t) => !keep.includes(t)).flatMap((t) => ["--external", `@opentui/core-${t}`])
const proc = Bun.spawnSync(
  [process.execPath, "build", "src/main.ts", "--compile", "--minify", ...externals, "--outfile", "dist/daex-tui"],
  { stdout: "inherit", stderr: "inherit" },
)
process.exit(proc.exitCode ?? 1)
