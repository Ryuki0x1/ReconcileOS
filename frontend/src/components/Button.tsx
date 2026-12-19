import { forwardRef, type ButtonHTMLAttributes, type ReactNode } from "react";
import type { LucideIcon } from "lucide-react";
import "./Button.css";

export type ButtonVariant = "primary" | "secondary" | "quiet";
export type ButtonSize = "sm" | "md" | "lg";

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: ButtonSize;
  block?: boolean;
  icon?: LucideIcon;
  iconPosition?: "start" | "end";
  busy?: boolean;
  children: ReactNode;
}

const ICON_SIZE: Record<ButtonSize, number> = {
  sm: 14,
  md: 14,
  lg: 16,
};

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  {
    variant = "secondary",
    size = "md",
    block = false,
    icon: Icon,
    iconPosition = "start",
    busy = false,
    className,
    type = "button",
    disabled,
    children,
    ...rest
  },
  ref,
) {
  const classes = [
    "ros-button",
    `ros-button--${variant}`,
    `ros-button--${size}`,
    Icon ? "ros-button--has-icon" : null,
    block ? "ros-button--block" : null,
    busy ? "ros-button--busy" : null,
    className,
  ]
    .filter(Boolean)
    .join(" ");

  const iconNode = Icon ? (
    <span className="ros-button__icon" aria-hidden="true">
      <Icon size={ICON_SIZE[size]} />
    </span>
  ) : null;

  return (
    <button
      {...rest}
      ref={ref}
      type={type}
      className={classes}
      disabled={disabled}
      aria-busy={busy ? true : undefined}
    >
      {iconPosition === "start" ? iconNode : null}
      <span className="ros-button__label">{children}</span>
      {iconPosition === "end" ? iconNode : null}
    </button>
  );
});
