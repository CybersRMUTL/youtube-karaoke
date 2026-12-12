/**
 * Real-time dual-grain Hann-windowed Pitch Shifter AudioWorkletProcessor.
 * Shifts pitch by `semitones` (-12 to +12) without changing playback tempo.
 */
class PitchShifterProcessor extends AudioWorkletProcessor {
  static get parameterDescriptors() {
    return [
      {
        name: "semitones",
        defaultValue: 0,
        minValue: -12,
        maxValue: 12,
        automationRate: "k-rate",
      },
    ];
  }

  constructor() {
    super();
    this.bufferSize = 8192;
    this.grainSize = 2048;
    this.buffers = [
      new Float32Array(this.bufferSize),
      new Float32Array(this.bufferSize),
    ];
    this.writeIndex = 0;
    this.phase = 0;
  }

  _readLinear(buf, index) {
    const size = this.bufferSize;
    const wrapped = ((index % size) + size) % size;
    const i0 = Math.floor(wrapped);
    const i1 = (i0 + 1) % size;
    const frac = wrapped - i0;
    return buf[i0] * (1 - frac) + buf[i1] * frac;
  }

  process(inputs, outputs, parameters) {
    const input = inputs[0];
    const output = outputs[0];
    if (!input || input.length === 0 || !output || output.length === 0) {
      return true;
    }

    const semitones = parameters.semitones[0];
    const numChannels = Math.min(input.length, output.length, 2);
    const numFrames = output[0].length;

    // Zero-latency bypass when key is 0
    if (Math.abs(semitones) < 0.01) {
      for (let ch = 0; ch < numChannels; ch++) {
        const inCh = input[ch];
        const outCh = output[ch];
        const buf = this.buffers[ch];
        let w = this.writeIndex;
        for (let i = 0; i < numFrames; i++) {
          buf[w] = inCh[i];
          outCh[i] = inCh[i];
          w = (w + 1) % this.bufferSize;
        }
      }
      this.writeIndex = (this.writeIndex + numFrames) % this.bufferSize;
      return true;
    }

    const pitchRatio = Math.pow(2, semitones / 12);
    const phaseStep = (1 - pitchRatio) / this.grainSize;

    for (let i = 0; i < numFrames; i++) {
      const pA = this.phase;
      const pB = (pA + 0.5) % 1;

      const delayA = pA * this.grainSize;
      const delayB = pB * this.grainSize;

      // Hann windows offset by 0.5 sum to exactly 1.0
      const winA = 0.5 * (1 - Math.cos(2 * Math.PI * pA));
      const winB = 0.5 * (1 - Math.cos(2 * Math.PI * pB));

      for (let ch = 0; ch < numChannels; ch++) {
        const buf = this.buffers[ch];
        buf[this.writeIndex] = input[ch][i];

        const sA = this._readLinear(buf, this.writeIndex - delayA);
        const sB = this._readLinear(buf, this.writeIndex - delayB);
        output[ch][i] = sA * winA + sB * winB;
      }

      // If mono input -> stereo output, mirror channel 0
      if (numChannels === 1 && output.length > 1) {
        output[1][i] = output[0][i];
      }

      this.writeIndex = (this.writeIndex + 1) % this.bufferSize;
      this.phase = (((this.phase + phaseStep) % 1) + 1) % 1;
    }

    return true;
  }
}

registerProcessor("pitch-shifter-processor", PitchShifterProcessor);
