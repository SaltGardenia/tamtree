import { describe, expect, it } from 'vitest';

import { arePortsCompatible, PORT_COLORS } from './ports';
import type { PortType } from '../types';

const AI_TYPES: PortType[] = [
  'ai_model',
  'ai_tool',
  'ai_memory',
  'ai_knowledge',
  'ai_persona',
  'ai_skill',
  'ai_guardrail',
];

describe('arePortsCompatible', () => {
  it('lets data ports feed main inputs', () => {
    expect(arePortsCompatible('main', 'main')).toBe(true);
    expect(arePortsCompatible('error', 'main')).toBe(true);
  });

  it('never lets anything feed an error input', () => {
    expect(arePortsCompatible('main', 'error')).toBe(false);
    expect(arePortsCompatible('error', 'error')).toBe(false);
  });

  it('connects ai ports only to their own type', () => {
    for (const type of AI_TYPES) {
      expect(arePortsCompatible(type, type)).toBe(true);
    }
    expect(arePortsCompatible('ai_model', 'ai_tool')).toBe(false);
    expect(arePortsCompatible('ai_guardrail', 'ai_skill')).toBe(false);
  });

  it('keeps data and ai ports apart', () => {
    for (const type of AI_TYPES) {
      expect(arePortsCompatible(type, 'main')).toBe(false);
      expect(arePortsCompatible('main', type)).toBe(false);
      expect(arePortsCompatible('error', type)).toBe(false);
    }
  });
});

describe('PORT_COLORS', () => {
  it('covers every port type and keeps error on the critical accent', () => {
    const types: PortType[] = ['main', 'error', ...AI_TYPES];
    for (const type of types) {
      expect(PORT_COLORS[type]).toBeTruthy();
    }
    expect(PORT_COLORS.error).toBe('var(--danger)');
  });
});
