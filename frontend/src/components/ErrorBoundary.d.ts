import type { Component, ReactNode } from "react";

export default class ErrorBoundary extends Component<{
  children: ReactNode;
  fallback?: ReactNode;
  resetKey?: string;
}> {}
