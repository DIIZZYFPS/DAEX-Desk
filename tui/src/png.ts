// Just enough PNG for maps.png (8-bit RGB, not interlaced), so the terminal app needs no image library.
import { inflateSync } from "node:zlib"

export function readPng(b: Buffer) {
  let p = 8, w = 0, h = 0
  const idat: Buffer[] = []
  while (p < b.length) {
    const n = b.readUInt32BE(p), k = b.toString("latin1", p + 4, p + 8), d = b.subarray(p + 8, p + 8 + n)
    if (k === "IHDR") {
      w = d.readUInt32BE(0)
      h = d.readUInt32BE(4)
      if (d[8] !== 8 || d[9] !== 2 || d[12] !== 0) throw new Error("maps.png must be 8-bit RGB, not interlaced")
    } else if (k === "IDAT") idat.push(d)
    p += n + 12
  }
  const raw = inflateSync(Buffer.concat(idat)), s = w * 3, px = new Uint8Array(s * h), out = new Uint8ClampedArray(w * h * 4)
  for (let y = 0; y < h; y++) {
    const f = raw[y * (s + 1)]!
    for (let x = 0; x < s; x++) {
      const a = x >= 3 ? px[y * s + x - 3]! : 0, u = y ? px[(y - 1) * s + x]! : 0, c = x >= 3 && y ? px[(y - 1) * s + x - 3]! : 0
      let q = 0
      if (f === 1) q = a
      else if (f === 2) q = u
      else if (f === 3) q = (a + u) >> 1
      else if (f === 4) {
        const e = a + u - c, A = Math.abs(e - a), U = Math.abs(e - u), C = Math.abs(e - c)
        q = A <= U && A <= C ? a : U <= C ? u : c
      }
      px[y * s + x] = (raw[y * (s + 1) + 1 + x]! + q) & 255
    }
  }
  for (let i = 0; i < w * h; i++) {
    out[i * 4] = px[i * 3]!
    out[i * 4 + 1] = px[i * 3 + 1]!
    out[i * 4 + 2] = px[i * 3 + 2]!
    out[i * 4 + 3] = 255
  }
  return { w, h, d: out }
}
