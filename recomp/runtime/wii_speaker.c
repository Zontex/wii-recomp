// The simulated Wii Remote's speaker, as WiiBrew's Wiimote#Speaker page describes it. The
// game sets it up through its registers (0xa20000 on), switches it on (report 0x14) and
// unmutes it (0x19), then streams up to 20 bytes a report (0x18): 4-bit Yamaha ADPCM, two
// samples a byte with the high four bits first, or 8-bit signed PCM, at a rate it chooses.
// A real remote plays them on its own small speaker. Here they wait in a ring at that rate
// and are mixed into the console's sound as it's played, centred, the same for every
// remote. WII_RECOMP_SPEAKER=off keeps them silent, as it does for a real remote.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "audio.h"
#include "bluetooth.h"
#include "gaps.h"
#include "wii_speaker.h"

enum {
  // Registers: the game writes 0x08 at 1, then seven bytes at 1 (0, format, the rate's
  // value low byte first, volume, 0, 0), then 0x01 at 8 to play.
  REGISTER_BYTES = 10, FORMAT = 2, RATE_LOW = 3, RATE_HIGH = 4, VOLUME = 5, SETUP_START = 1,
  FORMAT_ADPCM = 0x00, FORMAT_PCM = 0x40,
  DATA_BYTES_MAX = 20, DATA_LENGTH_SHIFT = 3,
  SPEAKER_RING_SAMPLES = 4096,  // A power of two, past a second at any rate a game uses.
  PHASE_ONE = 1 << 16,  // A sample's step, in the fractions the mix moves by.
  STEP_START = 127, STEP_MAX = 24576,
};
// The rate is a clock divided by the value the game writes: 6 MHz for ADPCM, 12 MHz for
// PCM. Volume is out of 0x7f for ADPCM, 0xff for PCM.
#define ADPCM_CLOCK 6000000u
#define PCM_CLOCK 12000000u
#define ADPCM_FULL_VOLUME 0x7f
#define PCM_FULL_VOLUME 0xff
// A sound starts once 20 ms of it is waiting, or once the game has sent nothing more for
// as long, so a short one isn't held back.
#define START_DIVISOR 50u

static struct {
  uint8_t registers[REGISTER_BYTES];
  int on, muted;
  int32_t predictor, step;
  int16_t ring[SPEAKER_RING_SAMPLES];
  uint32_t read, written;  // Positions that wrap freely.
  uint32_t phase;          // How far past the sample at `read` the mix is, out of PHASE_ONE.
  uint32_t quiet;          // Output samples mixed since the last data.
  int playing;
  int told;                // This setup's first sound has been logged.
} speakers[BLUETOOTH_DEVICES];

static int switched_off(void) {
  static int off = -1;
  if (off < 0) off = getenv("WII_RECOMP_SPEAKER") && !strcmp(getenv("WII_RECOMP_SPEAKER"), "off");
  return off;
}

static int valid(int device) { return device >= 0 && device < BLUETOOTH_DEVICES; }

static void forget_sound(int device) {
  speakers[device].read = speakers[device].written = 0;
  speakers[device].phase = speakers[device].quiet = 0;
  speakers[device].playing = 0;
}

static void restart_decoder(int device) {
  speakers[device].predictor = 0;
  speakers[device].step = STEP_START;
}

void speaker_reset(int device) {
  if (!valid(device)) return;
  memset(&speakers[device], 0, sizeof speakers[device]);
  restart_decoder(device);
}

void speaker_write(int device, uint32_t address, const uint8_t *data, uint32_t bytes) {
  if (!valid(device)) return;
  for (uint32_t i = 0; i < bytes; i++) {
    if (address + i < REGISTER_BYTES) speakers[device].registers[address + i] = data[i];
  }
  // Each setup starts from the first register, and starts the decoder over.
  if (address <= SETUP_START && address + bytes > SETUP_START) restart_decoder(device);
  if (address <= VOLUME && address + bytes > FORMAT) speakers[device].told = 0;
}

void speaker_switch(int device, int on) {
  if (!valid(device)) return;
  if (on && !speakers[device].on) restart_decoder(device);
  speakers[device].on = on;
  if (!on) forget_sound(device);
}

void speaker_mute(int device, int muted) {
  if (!valid(device)) return;
  speakers[device].muted = muted;
  if (muted) forget_sound(device);
}

uint32_t speaker_rate(int device) {
  if (!valid(device)) return 0;
  const uint8_t *r = speakers[device].registers;
  uint32_t value = r[RATE_LOW] | (uint32_t)r[RATE_HIGH] << 8;
  if (!value) return 0;
  if (r[FORMAT] == FORMAT_ADPCM) return ADPCM_CLOCK / value;
  if (r[FORMAT] == FORMAT_PCM) return PCM_CLOCK / value;
  return 0;
}

uint32_t speaker_waiting(int device) { return valid(device) ? speakers[device].written - speakers[device].read : 0; }

// The decoder ffmpeg and Dolphin use for this format: each code moves the prediction by an
// odd multiple of an eighth of the step, then scales the step.
int16_t speaker_adpcm(int32_t *predictor, int32_t *step, uint8_t code) {
  static const int16_t scale[8] = {230, 230, 230, 230, 307, 409, 512, 614};  // Out of 256.
  int32_t difference = *step * (2 * (code & 7) + 1) / 8;
  *predictor += code & 8 ? -difference : difference;
  if (*predictor > INT16_MAX) *predictor = INT16_MAX;
  if (*predictor < INT16_MIN) *predictor = INT16_MIN;
  *step = *step * scale[code & 7] >> 8;
  if (*step < STEP_START) *step = STEP_START;
  if (*step > STEP_MAX) *step = STEP_MAX;
  return (int16_t)*predictor;
}

static void queue(int device, int32_t sample, int32_t volume, int32_t full) {
  if (speakers[device].written - speakers[device].read >= SPEAKER_RING_SAMPLES) return;  // Full: dropped.
  speakers[device].ring[speakers[device].written++ % SPEAKER_RING_SAMPLES] = (int16_t)(sample * volume / full);
}

void speaker_data(int device, const uint8_t *report, uint32_t bytes) {
  if (!valid(device) || bytes < 2 || switched_off() || !speakers[device].on || speakers[device].muted) return;
  uint32_t length = report[1] >> DATA_LENGTH_SHIFT;
  if (length > DATA_BYTES_MAX) length = DATA_BYTES_MAX;
  if (length > bytes - 2) length = bytes - 2;
  const uint8_t *data = report + 2, format = speakers[device].registers[FORMAT];
  int32_t volume = speakers[device].registers[VOLUME];
  if (format != FORMAT_ADPCM && format != FORMAT_PCM) {
    gap_hit("ctl.speaker", format);
    return;
  }
  if (!speaker_rate(device)) return;
  if (!speakers[device].told) {
    speakers[device].told = 1;
    fprintf(stderr, "speaker: player %d's remote plays %s at %u Hz, volume %d of %d\n", device + 1,
            format == FORMAT_PCM ? "8-bit PCM" : "4-bit ADPCM", speaker_rate(device), volume,
            format == FORMAT_PCM ? PCM_FULL_VOLUME : ADPCM_FULL_VOLUME);
  }
  for (uint32_t i = 0; i < length; i++) {
    if (format == FORMAT_PCM) {
      queue(device, (int8_t)data[i] * 256, volume, PCM_FULL_VOLUME);
      continue;
    }
    queue(device, speaker_adpcm(&speakers[device].predictor, &speakers[device].step, data[i] >> 4), volume, ADPCM_FULL_VOLUME);
    queue(device, speaker_adpcm(&speakers[device].predictor, &speakers[device].step, data[i] & 15), volume, ADPCM_FULL_VOLUME);
  }
  speakers[device].quiet = 0;
}

static int16_t clamp16(int32_t value) { return (int16_t)(value > INT16_MAX ? INT16_MAX : value < INT16_MIN ? INT16_MIN : value); }

// Each speaker's samples, stretched to the output rate by drawing a straight line between
// neighbours. A ring that runs dry waits to fill again before it plays on.
void speaker_mix(int16_t *stereo, uint32_t frames) {
  for (int device = 0; device < BLUETOOTH_DEVICES; device++) {
    uint32_t rate = speaker_rate(device);
    if (!rate || !speaker_waiting(device)) {
      speakers[device].playing = 0;
      continue;
    }
    speakers[device].quiet += frames;
    if (!speakers[device].playing) {
      if (speaker_waiting(device) < rate / START_DIVISOR && speakers[device].quiet < AUDIO_SAMPLE_RATE / START_DIVISOR) continue;
      speakers[device].playing = 1;
      speakers[device].phase = 0;
    }
    uint32_t step = (uint32_t)((uint64_t)rate * PHASE_ONE / AUDIO_SAMPLE_RATE);
    for (uint32_t i = 0; i < frames && speakers[device].playing; i++) {
      uint32_t at = speakers[device].read;
      int32_t now = speakers[device].ring[at % SPEAKER_RING_SAMPLES];
      int32_t next = speaker_waiting(device) > 1 ? speakers[device].ring[(at + 1) % SPEAKER_RING_SAMPLES] : now;
      int32_t sample = now + (int32_t)(((int64_t)(next - now) * speakers[device].phase) >> 16);
      stereo[i * 2] = clamp16(stereo[i * 2] + sample);
      stereo[i * 2 + 1] = clamp16(stereo[i * 2 + 1] + sample);
      speakers[device].phase += step;
      while (speakers[device].phase >= PHASE_ONE && speakers[device].playing) {
        speakers[device].phase -= PHASE_ONE;
        speakers[device].read++;
        if (!speaker_waiting(device)) speakers[device].playing = 0;
      }
    }
  }
}
