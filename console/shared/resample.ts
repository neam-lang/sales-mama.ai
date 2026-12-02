// 24 kHz PCM16 (our TTS) to 16 kHz PCM16 (what the face service takes): linear interpolation with the fractional
// position carried between chunks, so streamed chunks join without clicks. Pure and tested.
export class Down24to16 {
  private pos = 0;          // position in the input stream (samples), relative to the start of the next chunk
  private last = 0;         // the previous chunk's last sample, for interpolation across the join
  push(input: Int16Array): Int16Array {
    const step = 24000 / 16000;
    const out: number[] = [];
    let p = this.pos;
    while (p < input.length - 1 + 1e-9) {
      const i = Math.floor(p), f = p - i;
      const a = i < 0 ? this.last : input[i], b = input[Math.min(input.length - 1, i + 1)];
      out.push(Math.round(a + (b - a) * f));
      p += step;
    }
    this.pos = p - input.length;
    if (input.length) this.last = input[input.length - 1];
    return Int16Array.from(out);
  }
  reset() { this.pos = 0; this.last = 0; }
}
