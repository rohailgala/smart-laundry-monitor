#include <Wire.h>
#include <LiquidCrystal.h>
#include <math.h>
#include <string.h>

LiquidCrystal lcd(12, 7, 5, 4, 3, 2);
const uint8_t MPU = 0x68;
const uint8_t RED = 11, GREEN = 10, BLUE = 9;
const uint8_t BUZZER = 8, BUTTON = 6, POWER = 13;
const unsigned long SAMPLE_MS = 20;
const unsigned long WINDOW_MS = 1000;
const float MOTION_ON = 140.0f;
const float QUIET_BELOW = 120.0f;
const uint8_t START_CONFIRM_WINDOWS = 30;
const uint8_t RESUME_CONFIRM_WINDOWS = 10;
const unsigned long DONE_QUIET_MS = 300000UL;

enum State { IDLE, MONITORING, RUNNING, DONE };
State state = IDLE;
bool sensorFault = false, ready = false;
bool quietPending = false, windowBad = false, haveSample = false;
unsigned long quietSince = 0, lastSample = 0, windowStart = 0, origin = 0;
unsigned long lastWakeAttempt = 0, buzzerStarted = 0;
bool buzzerOn = false;
uint16_t samples = 0;
float meanAxis[3] = {0, 0, 0}, m2[3] = {0, 0, 0};
float recent[5] = {0, 0, 0, 0, 0};
uint8_t recentCount = 0, recentNext = 0, highWindows = 0;
uint8_t startHighWindows = 0;
unsigned long startCandidateSince = 0, loadStartedAt = 0, loadFinishedAt = 0;
float lastRms = 0, filteredRms = 0;
char lastCommandId[13] = "";

const char *stateName() {
  if (sensorFault) return "SENSOR_ERROR";
  switch (state) {
    case IDLE: return "IDLE";
    case MONITORING: return "MONITORING";
    case RUNNING: return quietPending ? "CHECKING_END" : "RUNNING";
    case DONE: return "DONE";
  }
  return "UNKNOWN";
}

void resetWindow() {
  samples = 0; windowBad = false;
  for (uint8_t i = 0; i < 3; ++i) { meanAxis[i] = 0; m2[i] = 0; }
}

void resetEvidence() {
  recentCount = 0; recentNext = 0; highWindows = 0;
  startHighWindows = 0;
  quietPending = false;
}

// Welford's update avoids storing 50 samples or squaring 16-bit integers.
void addSample(const int16_t axes[3]) {
  ++samples;
  for (uint8_t i = 0; i < 3; ++i) {
    float delta = (float)axes[i] - meanAxis[i];
    meanAxis[i] += delta / samples;
    float deltaAfter = (float)axes[i] - meanAxis[i];
    m2[i] += delta * deltaAfter;
  }
}

float medianFive() {
  float sorted[5];
  for (uint8_t i = 0; i < 5; ++i) sorted[i] = recent[i];
  for (uint8_t i = 1; i < 5; ++i) {
    float value = sorted[i];
    int8_t j = i - 1;
    while (j >= 0 && sorted[j] > value) { sorted[j + 1] = sorted[j]; --j; }
    sorted[j + 1] = value;
  }
  return sorted[2];
}

void drawDisplay(unsigned long now) {
  digitalWrite(POWER, state != IDLE ? HIGH : LOW);
  digitalWrite(RED, sensorFault || state == DONE ? HIGH : LOW);
  digitalWrite(GREEN, !sensorFault && state == RUNNING ? HIGH : LOW);
  digitalWrite(BLUE, !sensorFault && state == MONITORING ? HIGH : LOW);
  lcd.setCursor(0, 0); lcd.print(F("                "));
  lcd.setCursor(0, 1); lcd.print(F("                "));
  lcd.setCursor(0, 0);
  if (sensorFault) {
    lcd.print(F("SENSOR ERROR")); lcd.setCursor(0, 1); lcd.print(F("Check connection")); return;
  }
  if (state == IDLE) {
    lcd.print(F("PRESS TO MONITOR")); lcd.setCursor(0, 1); lcd.print(F("Before wash start")); return;
  }
  if (state == DONE) {
    lcd.print(F("CYCLE DONE")); lcd.setCursor(0, 1); lcd.print(F("Press when empty")); return;
  }
  lcd.print(state == MONITORING ? F("MONITORING") : quietPending ? F("CHECKING END") : F("WASHER RUNNING"));
  lcd.setCursor(0, 1);
  if (quietPending) {
    lcd.print(F("Quiet ")); lcd.print((now - quietSince) / 1000);
    lcd.print('/'); lcd.print(DONE_QUIET_MS / 1000); lcd.print('s');
  } else {
    if (state == MONITORING && startHighWindows > 0) {
      lcd.print(F("Start ")); lcd.print(startHighWindows);
      lcd.print('/'); lcd.print(START_CONFIRM_WINDOWS); lcd.print('s');
    } else if (state == RUNNING) {
      unsigned long elapsed = (now - loadStartedAt) / 1000;
      lcd.print(F("Load ")); lcd.print(elapsed / 60); lcd.print('m');
      lcd.print(' '); lcd.print(elapsed % 60); lcd.print('s');
    } else {
      lcd.print(F("Motion: "));
      if (recentCount < 5) lcd.print(F("warming"));
      else lcd.print((unsigned long)filteredRms);
    }
  }
}

bool wakeSensor() {
  Wire.beginTransmission(MPU); Wire.write(0x6B); Wire.write(0);
  return Wire.endTransmission() == 0;
}

bool readAccel(int16_t axes[3]) {
  Wire.beginTransmission(MPU); Wire.write(0x3B);
  if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom(MPU, (uint8_t)6, (uint8_t)true) != 6) {
    while (Wire.available()) Wire.read();
    return false;
  }
  for (uint8_t i = 0; i < 3; ++i) {
    uint8_t hi = Wire.read(), lo = Wire.read();
    axes[i] = (int16_t)(((uint16_t)hi << 8) | lo);
  }
  return true;
}

void updateDecision(float rms, unsigned long now) {
  recent[recentNext] = rms; recentNext = (recentNext + 1) % 5;
  if (recentCount < 5) ++recentCount;
  if (recentCount < 5) return;
  filteredRms = medianFive();
  if (filteredRms >= MOTION_ON) {
    if (highWindows < RESUME_CONFIRM_WINDOWS) ++highWindows;
  } else highWindows = 0;

  if (state == MONITORING) {
    // Check unsmoothed windows too: the median must not hide an interrupted start.
    if (rms >= MOTION_ON && filteredRms >= MOTION_ON) {
      if (startHighWindows == 0) startCandidateSince = windowStart;
      if (startHighWindows < START_CONFIRM_WINDOWS) ++startHighWindows;
    } else startHighWindows = 0;
    if (startHighWindows >= START_CONFIRM_WINDOWS &&
        now - startCandidateSince >= START_CONFIRM_WINDOWS * WINDOW_MS) {
      state = RUNNING; loadStartedAt = startCandidateSince;
      highWindows = 0; quietPending = false;
      Serial.println(F("# event=RUNNING"));
    }
  } else if (state == RUNNING) {
    if (highWindows >= RESUME_CONFIRM_WINDOWS) quietPending = false;
    else if (filteredRms <= QUIET_BELOW && !quietPending) {
      quietPending = true; quietSince = now;
    }
    if (quietPending && now - quietSince >= DONE_QUIET_MS) {
      state = DONE; loadFinishedAt = now; quietPending = false;
      tone(BUZZER, 1000); buzzerOn = true; buzzerStarted = now;
      Serial.println(F("# event=DONE"));
    }
  }
}

void finishWindow(unsigned long now) {
  bool good = !windowBad && samples >= 45 && samples <= 55;
  sensorFault = !good;
  if (good) {
    float variance = (m2[0] + m2[1] + m2[2]) / samples;
    lastRms = sqrtf(variance > 0 ? variance : 0);
    updateDecision(lastRms, now);
  } else resetEvidence(); // Loss of data is never evidence of cycle completion.

  Serial.print(now - origin); Serial.print(',');
  if (good) Serial.print(lastRms, 2);
  Serial.print(',');
  if (good && recentCount >= 5) Serial.print(filteredRms, 2);
  Serial.print(','); Serial.print(stateName()); Serial.print(',');
  Serial.print(quietPending ? (now - quietSince) / 1000 : 0);
  Serial.print(','); Serial.print(good ? 1 : 0);
  Serial.print(',');
  if (state == RUNNING || state == DONE) {
    unsigned long end = state == DONE ? loadFinishedAt : now;
    Serial.print((end - loadStartedAt) / 1000);
  }
  Serial.println();
  drawDisplay(now);
}

void armMonitor(unsigned long now) {
  state = MONITORING; resetEvidence(); resetWindow(); windowStart = now;
  loadStartedAt = 0; loadFinishedAt = 0;
  Serial.println(F("# event=ARMED"));
}

void confirmCollected() {
  state = IDLE; resetEvidence(); noTone(BUZZER); buzzerOn = false;
  loadStartedAt = 0; loadFinishedAt = 0;
  Serial.println(F("# event=COLLECTED"));
}

// Only controls the monitor. These commands cannot start or stop the washer.
// Bounded input, no dynamic String allocation, and repeat-safe command IDs.
void checkSerial(unsigned long now) {
  static char line[24];
  static uint8_t used = 0;
  static bool overflow = false;
  for (uint8_t n = 0; n < 24 && Serial.available(); ++n) {
    char c = Serial.read();
    if (c == '\r') continue;
    if (c != '\n') {
      if (used < sizeof(line) - 1) line[used++] = c;
      else overflow = true;
      continue;
    }
    line[used] = '\0'; used = 0;
    if (overflow) { overflow = false; continue; }
    char *id = strchr(line, ':');
    if (!id) continue;
    *id++ = '\0';
    if (strlen(id) != 12) continue;
    bool goodId = true;
    for (uint8_t i = 0; i < 12; ++i) {
      char a = id[i];
      if (!((a >= '0' && a <= '9') || (a >= 'a' && a <= 'z') || (a >= 'A' && a <= 'Z'))) goodId = false;
    }
    if (!goodId) continue;
    bool accepted = strcmp(lastCommandId, id) == 0;
    if (!accepted && !sensorFault) {
      if (strcmp(line, "ARM") == 0 && state == IDLE) { armMonitor(now); accepted = true; }
      else if (strcmp(line, "COLLECT") == 0 && (state == DONE || state == IDLE)) { confirmCollected(); accepted = true; }
    }
    if (accepted) {
      strcpy(lastCommandId, id);
      Serial.print(F("# ack=")); Serial.println(id);
      drawDisplay(now);
    }
  }
}

void checkButton(unsigned long now) {
  static uint8_t lastRaw = HIGH, stable = HIGH;
  static unsigned long changedAt = 0;
  uint8_t raw = digitalRead(BUTTON);
  if (raw != lastRaw) { lastRaw = raw; changedAt = now; }
  if (now - changedAt < 30 || raw == stable) return;
  stable = raw;
  if (stable != LOW) return;
  if (state == IDLE) {
    armMonitor(now);
  } else if (state == DONE) {
    confirmCollected();
  }
  drawDisplay(now);
}

void setup() {
  pinMode(RED, OUTPUT); pinMode(GREEN, OUTPUT); pinMode(BLUE, OUTPUT);
  pinMode(BUZZER, OUTPUT); pinMode(POWER, OUTPUT); pinMode(BUTTON, INPUT_PULLUP);
  Serial.begin(115200); lcd.begin(16, 2);
  Wire.begin(); Wire.setWireTimeout(25000, true);
  ready = wakeSensor(); delay(100); // Startup wait before sampling begins.
  sensorFault = !ready;
  origin = millis(); windowStart = origin; lastSample = origin;
  Serial.println(F("# LaundryDetector v4: 30s start; provisional settings"));
  Serial.println(F("# motion_on=140 quiet_below=120 start_confirm_s=30 resume_confirm_s=10 quiet_timeout_s=300"));
  Serial.println(F("elapsed_ms,rms_raw,filtered_raw,state,quiet_s,valid_window,load_elapsed_s"));
  drawDisplay(origin);
}

void loop() {
  unsigned long now = millis();
  checkButton(now);
  checkSerial(now);
  if (buzzerOn && now - buzzerStarted >= 1000) { noTone(BUZZER); buzzerOn = false; }
  if (now - windowStart >= WINDOW_MS) {
    if (now - windowStart > 1100) windowBad = true;
    finishWindow(now); resetWindow(); windowStart = now;
  }
  if (!ready && now - lastWakeAttempt >= 1000) {
    lastWakeAttempt = now; ready = wakeSensor(); windowBad = true;
    return;
  }
  if (now - lastSample < SAMPLE_MS) return;
  if (haveSample && now - lastSample > 60) { windowBad = true; resetEvidence(); }
  lastSample = now; haveSample = true;
  int16_t axes[3];
  if (!ready || !readAccel(axes)) {
    windowBad = true; sensorFault = true; resetEvidence();
  } else addSample(axes);
}
