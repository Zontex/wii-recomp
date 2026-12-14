// The simulated Wii Remote's speaker. A real remote plays what the game streams to it;
// a simulated one plays it through the computer, mixed in with the console's sound.
#pragma once
#include <stdint.h>

// Each remote's own speaker, by its slot (0 to 3).
void speaker_write(int device, uint32_t address, const uint8_t *data, uint32_t bytes);  // Its registers, 0xa20000 on.
void speaker_switch(int device, int on);   // Output report 0x14.
void speaker_mute(int device, int muted);  // Output report 0x19.
void speaker_data(int device, const uint8_t *report, uint32_t bytes);  // Output report 0x18, from its first byte.
void speaker_reset(int device);

// Adds every speaker's sound to `frames` stereo samples at the console's output rate.
void speaker_mix(int16_t *stereo, uint32_t frames);

// Exposed for testing: the samples waiting to be played on a remote, at its own rate, and
// that rate (0 while the speaker can't play).
uint32_t speaker_waiting(int device);
uint32_t speaker_rate(int device);
// One 4-bit Yamaha ADPCM code turned into a sample, from and into the decoder's state.
int16_t speaker_adpcm(int32_t *predictor, int32_t *step, uint8_t code);
