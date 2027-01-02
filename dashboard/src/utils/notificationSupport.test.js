import { describe, it, expect } from 'vitest';
import { getNotificationSupport } from './notificationSupport.js';

const IPHONE =
  'Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1';
const MAC =
  'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15';
const ANDROID =
  'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36';

const win = (userAgent, { touch = 0, standalone, displayMode = false, notification = false } = {}) => ({
  navigator: { userAgent, maxTouchPoints: touch, standalone },
  matchMedia: () => ({ matches: displayMode }),
  ...(notification ? { Notification: {} } : {}),
});

describe('getNotificationSupport', () => {
  it('should ask iPhone and iPad browsers to install first', () => {
    expect(getNotificationSupport(win(IPHONE, { touch: 5 }))).toBe('ios-install');
    expect(getNotificationSupport(win(MAC, { touch: 5 }))).toBe('ios-install');
  });

  it('should be supported in the installed iOS app', () => {
    expect(getNotificationSupport(win(IPHONE, { standalone: true, notification: true }))).toBe('supported');
  });

  it('should not repeat the install step inside an installed app on old iOS', () => {
    expect(getNotificationSupport(win(IPHONE, { standalone: true }))).toBe('unsupported');
    expect(getNotificationSupport(win(IPHONE, { displayMode: true }))).toBe('unsupported');
  });

  it('should never show the install step on Android or a desktop', () => {
    expect(getNotificationSupport(win(ANDROID, { touch: 5 }))).toBe('unsupported');
    expect(getNotificationSupport(win(ANDROID, { touch: 5, notification: true }))).toBe('supported');
    expect(getNotificationSupport(win(MAC))).toBe('unsupported');
  });
});
