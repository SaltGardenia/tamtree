import { describe, expect, it } from 'vitest';

import {
  contentsSummary,
  fileBadge,
  fileRole,
  isTextPreviewable,
  outputTitle,
  primaryAsset,
  snippetLines,
} from './asset-groups';

const file = (name: string, mime_type: string, kind = 'other') => ({ name, mime_type, kind });

describe('fileRole', () => {
  it.each([
    [file('Skit.mp4', 'video/mp4', 'video'), 'video'],
    [file('Skit.wav', 'audio/wav', 'audio'), 'audio'],
    [file('Skit.cover.png', 'image/png', 'image'), 'image'],
    [file('mark.svg', 'application/octet-stream', 'logo'), 'image'],
    [file('Skit.srt', 'application/x-subrip'), 'subtitles'],
    [file('Skit.vtt', 'application/octet-stream'), 'subtitles'],
    [file('Brief.pdf', 'application/pdf'), 'document'],
    [file('Skit.manifest.json', 'application/json'), 'data'],
    [file('rows.csv', 'text/csv'), 'data'],
    [file('Skit.txt', 'text/plain'), 'text'],
    [file('Inter.woff2', 'font/woff2', 'font'), 'font'],
    [file('blob.bin', 'application/octet-stream'), 'file'],
  ])('%o is %s', (asset, role) => {
    expect(fileRole(asset)).toBe(role);
  });
});

describe('fileBadge', () => {
  it('upper-cases a short extension', () => {
    expect(fileBadge('The Plant.thumbnail.png')).toBe('PNG');
  });

  it('has none for a name without an extension, or an implausibly long one', () => {
    expect(fileBadge('README')).toBeNull();
    expect(fileBadge('notes.backupcopy')).toBeNull();
  });
});

describe('contentsSummary', () => {
  it('counts each role once, media first, and pluralises per entry', () => {
    const items = [
      file('Skit.thumbnail.png', 'image/png', 'image'),
      file('Skit.cover.png', 'image/png', 'image'),
      file('Skit.manifest.json', 'application/json'),
      file('Skit.txt', 'text/plain'),
      file('Skit.srt', 'application/x-subrip'),
      file('Skit.mp4', 'video/mp4', 'video'),
    ];
    expect(contentsSummary(items).map((entry) => `${entry.count} ${entry.label}`)).toEqual([
      '1 video',
      '2 images',
      '1 subtitle track',
      '1 text file',
      '1 data file',
    ]);
  });

  it('is empty for no files', () => {
    expect(contentsSummary([])).toEqual([]);
  });
});

describe('primaryAsset', () => {
  it('prefers video, then audio, then image, then the first file', () => {
    const srt = file('a.srt', 'application/x-subrip');
    const png = file('a.png', 'image/png', 'image');
    const wav = file('a.wav', 'audio/wav', 'audio');
    const mp4 = file('a.mp4', 'video/mp4', 'video');
    expect(primaryAsset([srt, png, wav, mp4])).toBe(mp4);
    expect(primaryAsset([srt, png, wav])).toBe(wav);
    expect(primaryAsset([srt, png])).toBe(png);
    expect(primaryAsset([srt])).toBe(srt);
    expect(primaryAsset([])).toBeUndefined();
  });
});

describe('outputTitle', () => {
  const named = (...names: string[]) => names.map((name) => ({ name }));

  it('is the shared name stem of a run\'s files', () => {
    expect(
      outputTitle(named('The Plant.mp4', 'The Plant.thumbnail.png', 'The Plant.srt'), 'Skits'),
    ).toBe('The Plant');
  });

  it('falls back to the workflow, then the first file', () => {
    expect(outputTitle(named('a.mp4', 'b.txt'), 'Skits')).toBe('Skits');
    expect(outputTitle(named('a.mp4', 'b.txt'), null)).toBe('a.mp4');
  });

  it('is a lone file\'s own name', () => {
    expect(outputTitle(named('brand.png'), 'Skits')).toBe('brand.png');
  });
});

describe('isTextPreviewable', () => {
  const sized = (name: string, mime_type: string, size_bytes = 100) => ({ name, mime_type, size_bytes });
  it.each([
    [sized('Skit.txt', 'text/plain'), true],
    [sized('Skit.manifest.json', 'application/json'), true],
    [sized('Skit.srt', 'application/x-subrip'), true],
    [sized('Skit.vtt', 'application/octet-stream'), true],
    [sized('Skit.mp4', 'video/mp4'), false],
    [sized('big.txt', 'text/plain', 64 * 1024 + 1), false],
  ])('%o → %s', (asset, expected) => {
    expect(isTextPreviewable(asset)).toBe(expected);
  });
});

describe('snippetLines', () => {
  it('keeps the first lines of plain text, dropping trailing blanks', () => {
    expect(snippetLines('a\nb\n\nc\nd\ne\nf\ng', 'x.txt')).toEqual(['a', 'b', '', 'c', 'd', 'e']);
    expect(snippetLines('one\r\ntwo\n\n', 'x.txt')).toEqual(['one', 'two']);
  });

  it('reads subtitles as what is said, not cue numbers and timings', () => {
    const srt = '1\n00:00:01,000 --> 00:00:02,000\nHello there.\n\n2\n00:00:03,000 --> 00:00:04,000\nHi.\n';
    expect(snippetLines(srt, 'Skit.srt')).toEqual(['Hello there.', 'Hi.']);
    expect(snippetLines('WEBVTT\n\n00:01.000 --> 00:02.000\nHey', 'Skit.vtt')).toEqual(['Hey']);
  });
});
