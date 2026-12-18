// Which folder a window opens, from where it was started.
import { afterAll, expect, test } from "bun:test"
import { mkdirSync, mkdtempSync, realpathSync, rmSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { folderHere } from "../src/config"

const home = realpathSync(mkdtempSync(join(tmpdir(), "daex-home-")))
afterAll(() => rmSync(home, { recursive: true, force: true }))
const at = (...p: string[]) => join(home, ...p)
for (const d of [["repo", ".git"], ["repo", "src", "deep"], ["listed", "sub"], ["listed", "inner", ".git"], ["plain", "sub"]]) mkdirSync(at(...d), { recursive: true })

test("the project or checkout it is in, else the folder itself, and none at home or above", () => {
  const open = (p: string, listed = [at("listed")]) => folderHere(p, listed, home)
  expect(open(at("repo", "src", "deep"))).toBe(at("repo"))
  expect(open(at("listed", "sub"))).toBe(at("listed"))
  expect(open(at("listed", "inner"))).toBe(at("listed", "inner")) // the innermost
  expect(open(at("plain", "sub"))).toBe(at("plain", "sub"))
  expect(open(home)).toBe("")
  expect(open(join(home, ".."))).toBe("")
  expect(open(at("plain"), [home])).toBe(at("plain")) // home being listed does not swallow all in it
})
