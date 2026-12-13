// Renders crowd effects off the main thread so the stage video and lyrics never stutter.
import { render } from "./crowd-sfx.js";

self.onmessage = (event) => {
  const { id, effect, sampleRate } = event.data;
  try {
    const take = render(effect, sampleRate);
    self.postMessage({ id, ok: true, ...take }, [take.left.buffer, take.right.buffer]);
  } catch (err) {
    self.postMessage({ id, ok: false, error: String(err) });
  }
};
