import { forwardRef, type ButtonHTMLAttributes, type ReactNode } from "react";
import type { LucideIcon } from "lucide-react";
import { Button as ShadcnButton } from "./ui/button";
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

const ICON_CLASS: Record<ButtonSize, string> = {
  sm: "size-3.5",
  md: "size-3.5",
  lg: "size-4",
};

// Map the ReconcileOS action API onto the upstream shadcn/ui Button variants.
const SHADCN_VARIANT: Record<ButtonVariant, "default" | "outline" | "ghost"> = {
  primary: "default",
  secondary: "outline",
  quiet: "ghost",
};

const SHADCN_SIZE: Record<ButtonSize, "sm" | "default" | "lg"> = {
  sm: "sm",
  md: "default",
  lg: "lg",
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
    <span
      className="ros-button__icon"
      data-icon={iconPosition === "start" ? "inline-start" : "inline-end"}
      aria-hidden="true"
    >
      <Icon size={ICON_SIZE[size]} className={ICON_CLASS[size]} />
    </span>
  ) : null;

  return (
    <ShadcnButton
      {...rest}
      ref={ref}
      variant={SHADCN_VARIANT[variant]}
      size={SHADCN_SIZE[size]}
      type={type}
      className={classes}
      disabled={disabled}
      aria-busy={busy ? true : undefined}
    >
      {iconPosition === "start" ? iconNode : null}
      <span className="ros-button__label">{children}</span>
      {iconPosition === "end" ? iconNode : null}
    </ShadcnButton>
  );
});
