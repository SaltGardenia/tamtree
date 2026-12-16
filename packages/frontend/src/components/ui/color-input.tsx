import { cn } from '../../lib/ui/utils';
import { Input } from './input';

/**
 * A colour, as a swatch you can pick from and a hex you can paste into.
 *
 * It is here rather than in the one page that renders it because the raw
 * `<input type="color">` underneath is exactly what `components/ui/` is for:
 * a native control with a browser-supplied appearance, wrapped once so
 * the recipe beside it — border, radius, height — cannot be re-typed a second
 * way. The widget builder was the only caller when this landed; a workspace
 * theme setting is the obvious second.
 *
 * The two halves are **one value**. The swatch is the picker and the text field
 * is what you paste a brand hex into, so both write the same string and neither
 * validates it — a half-typed `#1f6` is a value in transit, not an error, and a
 * field that marks it invalid on the third keystroke is a field you cannot type
 * in. `fallback` is what the swatch shows while the text is not yet a colour
 * the browser can parse, so the picker never blanks to black mid-word.
 */
export interface ColorInputProps {
  /** Goes on the **text** half — that is the one a `Field`'s label points at. */
  id: string;
  value: string;
  onChange: (value: string) => void;
  /** Shown in the swatch when `value` is empty or not yet a valid colour. */
  fallback: string;
  placeholder?: string;
  disabled?: boolean;
  className?: string;
  'aria-describedby'?: string;
  'aria-invalid'?: boolean;
}

/** Does the browser's colour input accept this? It only ever takes a full
 *  `#rrggbb`, and hands back `#000000` for anything else — which is what makes
 *  a half-typed hex look like a deliberate black. */
export function isHexColor(value: string): boolean {
  return /^#[0-9a-fA-F]{6}$/.test(value.trim());
}

export function ColorInput({
  id,
  value,
  onChange,
  fallback,
  placeholder,
  disabled,
  className,
  'aria-describedby': describedBy,
  'aria-invalid': invalid,
}: ColorInputProps) {
  const swatch = isHexColor(value) ? value.trim() : fallback;
  return (
    <div className={cn('flex items-center gap-2', className)}>
      <input
        type="color"
        // Labelled in its own right: it is a second control under one `Field`
        // label, and "Accent colour" already names the text half.
        aria-label="Colour swatch"
        disabled={disabled}
        className="h-9 w-10 shrink-0 cursor-pointer rounded-sm border border-line-2 bg-surface disabled:cursor-not-allowed disabled:opacity-60"
        value={swatch}
        onChange={(event) => onChange(event.target.value)}
      />
      <Input
        id={id}
        className="font-mono"
        placeholder={placeholder}
        disabled={disabled}
        aria-describedby={describedBy}
        aria-invalid={invalid}
        value={value}
        onChange={(event) => onChange(event.target.value)}
      />
    </div>
  );
}
