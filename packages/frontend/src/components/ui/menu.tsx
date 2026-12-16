/**
 * Menu — dropdown menu built on Radix DropdownMenu for
 * proper keyboard nav and focus management. Exports Menu (Root + Trigger),
 * MenuContent, MenuItem, MenuSeparator.
 */

import * as DropdownMenu from '@radix-ui/react-dropdown-menu';
import { Check } from 'lucide-react';
import { type ComponentPropsWithoutRef, type ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';

export const Menu = DropdownMenu.Root;
export const MenuTrigger = DropdownMenu.Trigger;

export function MenuContent({
  className,
  align = 'end',
  sideOffset = 6,
  children,
  ...props
}: ComponentPropsWithoutRef<typeof DropdownMenu.Content>) {
  return (
    <DropdownMenu.Portal>
      <DropdownMenu.Content
        align={align}
        sideOffset={sideOffset}
        className={cn(
          'z-50 max-h-80 min-w-[180px] max-w-[22rem] overflow-y-auto rounded-btn border border-line-2 bg-popover py-1 shadow-pop',
          'data-[state=open]:animate-[fadeInDown_150ms_ease]',
          className,
        )}
        {...props}
      >
        {children}
      </DropdownMenu.Content>
    </DropdownMenu.Portal>
  );
}

export interface MenuItemProps
  extends Omit<ComponentPropsWithoutRef<typeof DropdownMenu.Item>, 'onSelect'> {
  icon?: ReactNode;
  danger?: boolean;
  onSelect?: (event: Event) => void;
}

export function MenuItem({
  className,
  icon,
  danger,
  disabled,
  children,
  ...props
}: MenuItemProps) {
  return (
    <DropdownMenu.Item
      disabled={disabled}
      className={cn(
        'flex w-full cursor-pointer items-center gap-3 px-4 py-2 text-sm font-medium text-ink outline-none',
        'data-[highlighted]:bg-hover',
        danger && 'text-danger-ink data-[highlighted]:bg-danger-soft',
        disabled && 'pointer-events-none opacity-50',
        className,
      )}
      {...props}
    >
      {icon && <span className={cn('shrink-0', !danger && 'text-ink-3')}>{icon}</span>}
      {children}
    </DropdownMenu.Item>
  );
}

/**
 * A menu item that toggles a boolean, for the field-row `⋯` menu's
 * "Always sent". Built on Radix `CheckboxItem` rather than a `Checkbox`
 * inside a plain `MenuItem`: the indicator has to sit in `onCheckedChange`,
 * not `onSelect`, or the menu closes before the state update lands.
 */
export type MenuCheckboxItemProps = Omit<
  ComponentPropsWithoutRef<typeof DropdownMenu.CheckboxItem>,
  'onSelect'
>;

export function MenuCheckboxItem({ className, children, ...props }: MenuCheckboxItemProps) {
  return (
    <DropdownMenu.CheckboxItem
      className={cn(
        'flex w-full cursor-pointer items-center gap-3 px-4 py-2 text-sm font-medium text-ink outline-none',
        'data-[highlighted]:bg-hover',
        className,
      )}
      {...props}
    >
      <span className="grid size-4 shrink-0 place-items-center text-brand-ink">
        <DropdownMenu.ItemIndicator>
          <Check size={14} strokeWidth={2.5} />
        </DropdownMenu.ItemIndicator>
      </span>
      {children}
    </DropdownMenu.CheckboxItem>
  );
}

export function MenuSeparator() {
  return <DropdownMenu.Separator className="my-1 h-px bg-line" />;
}
