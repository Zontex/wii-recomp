// The simulated Wii Remote's speaker: its registers and rate, both sample formats, the
// ADPCM decoder against the textbook form of it, and how its sound is mixed in.
#include "../../recomp/runtime/wii_speaker.c"
#include "../harness.h"

static int gaps;
void gap_hit(const char *id, uint32_t detail) { gaps++; }

// The decoder as ffmpeg writes it: one table of signed differences, one of step scales.
static int16_t textbook(int32_t *predictor, int32_t *step, uint8_t code) {
  static const int difference[16] = {1, 3, 5, 7, 9, 11, 13, 15, -1, -3, -5, -7, -9, -11, -13, -15};
  static const int scale[16] = {230, 230, 230, 230, 307, 409, 512, 614, 230, 230, 230, 230, 307, 409, 512, 614};
  *predictor += *step * difference[code] / 8;
  *predictor = *predictor > 32767 ? 32767 : *predictor < -32768 ? -32768 : *predictor;
  *step = *step * scale[code] >> 8;
  *step = *step < 127 ? 127 : *step > 24576 ? 24576 : *step;
  return (int16_t)*predictor;
}

static void set_up(int device, uint8_t format, uint16_t rate_value, uint8_t volume) {
  const uint8_t reset = 0x08, play = 0x01;
  const uint8_t setup[7] = {0x00, format, (uint8_t)rate_value, (uint8_t)(rate_value >> 8), volume, 0, 0};
  speaker_write(device, 0x09, &play, 1);
  speaker_write(device, 0x01, &reset, 1);
  speaker_write(device, 0x01, setup, sizeof setup);
  speaker_write(device, 0x08, &play, 1);
}

// A report of `bytes` bytes, each `value`, with the rumble bit as given.
static void send(int device, uint8_t value, uint32_t bytes, int rumble) {
  uint8_t report[22] = {0x18, (uint8_t)(bytes << 3 | rumble)};
  memset(report + 2, value, sizeof report - 2);
  speaker_data(device, report, sizeof report);
}

static int all_zero(const int16_t *samples, uint32_t count) {
  for (uint32_t i = 0; i < count; i++) {
    if (samples[i]) return 0;
  }
  return 1;
}

int main(void) {
  // The decoder: the first steps by hand, then a long made-up stream against the textbook form.
  int32_t predictor = 0, step = 127;
  CHECK_EQ((uint16_t)speaker_adpcm(&predictor, &step, 0), 15);  // An eighth of the step.
  CHECK_EQ(step, 127);  // Scaled down, held at the floor.
  CHECK_EQ((uint16_t)speaker_adpcm(&predictor, &step, 7), 253);  // 15 eighths more.
  CHECK_EQ(step, 304);
  CHECK_EQ((uint16_t)speaker_adpcm(&predictor, &step, 8), 215);  // The sign bit: an eighth less.
  int32_t ours_predictor = 0, ours_step = 127, book_predictor = 0, book_step = 127;
  uint32_t seed = 1;
  for (int i = 0; i < 100000; i++) {
    seed = seed * 1103515245u + 12345u;
    uint8_t code = (uint8_t)(seed >> 16 & 15);
    if (i % 5000 < 300) code = i % 5000 < 150 ? 7 : 15;  // Runs that reach both limits.
    int16_t ours = speaker_adpcm(&ours_predictor, &ours_step, code), book = textbook(&book_predictor, &book_step, code);
    if (ours != book || ours_step != book_step) {
      CHECK_EQ((uint16_t)ours, (uint16_t)book);
      break;
    }
  }
  predictor = 0, step = 127;
  for (int i = 0; i < 40; i++) speaker_adpcm(&predictor, &step, 7);
  CHECK_EQ(predictor, 32767);
  CHECK_EQ(step, 24576);

  // The rate: 6 MHz over the value for ADPCM, 12 MHz for PCM. Nothing plays without a setup.
  speaker_reset(0);
  CHECK_EQ(speaker_rate(0), 0);
  set_up(0, 0x00, 2000, 0x7f);
  CHECK_EQ(speaker_rate(0), 3000);
  set_up(1, 0x40, 4000, 0xff);
  CHECK_EQ(speaker_rate(1), 3000);
  CHECK_EQ(speaker_rate(2), 0);  // Each remote has its own.

  // Data counts only while the speaker is on and not muted.
  send(0, 0x77, 20, 0);
  CHECK_EQ(speaker_waiting(0), 0);
  speaker_switch(0, 1);
  speaker_mute(0, 1);
  send(0, 0x77, 20, 0);
  CHECK_EQ(speaker_waiting(0), 0);
  speaker_mute(0, 0);
  send(0, 0x77, 20, 1);  // The rumble bit isn't part of the length.
  CHECK_EQ(speaker_waiting(0), 40);  // Two samples a byte.
  send(0, 0x77, 31, 0);  // At most 20 bytes a report.
  CHECK_EQ(speaker_waiting(0), 80);
  speaker_mute(0, 1);  // Muting drops what's waiting.
  CHECK_EQ(speaker_waiting(0), 0);
  speaker_mute(0, 0);

  // PCM is one signed byte a sample, at the game's volume out of 0xff.
  speaker_switch(1, 1);
  send(1, 0x7f, 20, 0);
  CHECK_EQ(speaker_waiting(1), 20);
  CHECK_EQ((uint16_t)speakers[1].ring[0], 0x7f00);
  set_up(1, 0x40, 4000, 0x80);
  send(1, 0x80, 1, 0);
  CHECK_EQ((uint16_t)speakers[1].ring[20], (uint16_t)(-32768 * 0x80 / 0xff));
  speaker_switch(1, 0);  // Switched off: what's waiting goes.
  CHECK_EQ(speaker_waiting(1), 0);

  // A setup starts the decoder over: the same byte decodes the same after one.
  set_up(0, 0x00, 2000, 0x7f);
  send(0, 0x17, 1, 0);
  int16_t first[2] = {speakers[0].ring[0], speakers[0].ring[1]};
  speaker_mute(0, 1);
  speaker_mute(0, 0);
  set_up(0, 0x00, 2000, 0x7f);
  send(0, 0x17, 1, 0);
  CHECK_EQ((uint16_t)speakers[0].ring[0], (uint16_t)first[0]);
  CHECK_EQ((uint16_t)speakers[0].ring[1], (uint16_t)first[1]);
  speaker_mute(0, 1);
  speaker_mute(0, 0);

  // The mix waits for 20 ms of sound (60 samples at 3 kHz) before it starts.
  static int16_t out[2048 * 2];
  set_up(0, 0x00, 2000, 0x7f);
  send(0, 0x77, 20, 0);
  memset(out, 0, sizeof out);
  speaker_mix(out, 8);
  CHECK(all_zero(out, 16));
  CHECK_EQ(speaker_waiting(0), 40);
  send(0, 0x77, 20, 0);
  memset(out, 0, sizeof out);
  speaker_mix(out, 1);
  CHECK_EQ((uint16_t)out[0], (uint16_t)speakers[0].ring[0]);  // The first sample, on both sides.
  CHECK_EQ((uint16_t)out[1], (uint16_t)speakers[0].ring[0]);
  // 80 samples at 3 kHz last 853 samples at 32 kHz; then the ring is dry and the mix stops.
  memset(out, 0, sizeof out);
  speaker_mix(out, 2048);
  CHECK_EQ(speaker_waiting(0), 0);
  CHECK(out[852 * 2] != 0);
  CHECK(all_zero(out + 853 * 2, (2048 - 853) * 2));
  CHECK_EQ(speakers[0].playing, 0);

  // Between two samples, a straight line: at 16 kHz each sample covers two of the output's,
  // and the second is half way.
  speaker_mute(0, 1);
  speaker_mute(0, 0);
  set_up(0, 0x40, 750, 0xff);
  uint8_t rising[22] = {0x18, 20 << 3};
  for (int i = 0; i < 20; i++) rising[2 + i] = (uint8_t)(i * 0x10);
  speaker_data(0, rising, sizeof rising);
  for (int i = 0; i < 15; i++) send(0, 0, 20, 0);  // 320 samples: 20 ms at 16 kHz.
  memset(out, 0, sizeof out);
  speaker_mix(out, 3);
  CHECK_EQ(out[0], 0);
  CHECK_EQ(out[2], 0x0800);
  CHECK_EQ(out[4], 0x1000);

  // A sound shorter than 20 ms plays once the game has gone quiet for as long.
  speaker_mute(0, 1);
  speaker_mute(0, 0);
  set_up(0, 0x00, 2000, 0x7f);
  send(0, 0x77, 10, 0);  // 20 samples: under the 60 a start waits for.
  memset(out, 0, sizeof out);
  speaker_mix(out, 600);
  CHECK(all_zero(out, 1200));
  speaker_mix(out + 600 * 2, 64);  // 664 samples of quiet: past 20 ms.
  CHECK(!all_zero(out + 600 * 2, 64 * 2));

  // Mixed in on top of the console's sound, held at the limit.
  speaker_mute(0, 1);
  speaker_mute(0, 0);
  set_up(0, 0x40, 4000, 0xff);
  for (int i = 0; i < 4; i++) send(0, 0x7f, 20, 0);
  for (int i = 0; i < 16; i++) out[i] = 32000;
  speaker_mix(out, 8);
  CHECK_EQ(out[0], 32767);
  CHECK_EQ(out[15], 32767);

  // A format the speaker doesn't have is reported and plays nothing.
  speaker_mute(0, 1);
  speaker_mute(0, 0);
  set_up(0, 0x20, 4000, 0xff);
  send(0, 0x7f, 20, 0);
  CHECK_EQ(gaps, 1);
  CHECK_EQ(speaker_waiting(0), 0);

  // A reset forgets the setup and the switches.
  speaker_reset(0);
  CHECK_EQ(speaker_rate(0), 0);
  CHECK_EQ(speakers[0].on, 0);
  return finish();
}
