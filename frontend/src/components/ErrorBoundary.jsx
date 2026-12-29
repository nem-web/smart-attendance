import React, { Component } from "react";
import PropTypes from "prop-types";
import { reportClientError } from "../utils/telemetry";

class ErrorBoundary extends Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false };
    this.handleReload = this.handleReload.bind(this);
  }

  static getDerivedStateFromError() {
    return { hasError: true };
  }

  componentDidUpdate(prevProps, prevState) {
    // A newly failing destination should show its own fallback, not retry immediately.
    if (prevState.hasError && this.state.hasError && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ hasError: false });
    }
  }

  componentDidCatch(error) {
    reportClientError(error, { source: "react.error_boundary" });
  }

  handleReload() {
    if (typeof window !== "undefined") {
      window.location.reload();
    }
  }

  render() {
    if (this.state.hasError) {
      if (this.props.fallback) {
        return this.props.fallback;
      }

      return (
        <div
          role="alert"
          className="min-h-screen flex items-center justify-center bg-[var(--bg-primary)] p-4"
        >
          <div className="max-w-md w-full bg-[var(--bg-card)] border border-[var(--border-color)] rounded-2xl shadow-lg p-6 text-center space-y-4">
            <h1 className="text-xl font-bold text-[var(--text-main)]">
              Something went wrong
            </h1>
            <p className="text-sm text-[var(--text-body)]">
              An unexpected error occurred while rendering this page. Please reload and try again.
            </p>
            <button
              type="button"
              onClick={this.handleReload}
              className="px-4 py-2 bg-[var(--primary)] text-[var(--text-on-primary)] rounded-xl font-semibold hover:bg-[var(--primary-hover)] transition"
            >
              Reload page
            </button>
          </div>
        </div>
      );
    }

    return this.props.children;
  }
}

ErrorBoundary.propTypes = {
  children: PropTypes.node.isRequired,
  fallback: PropTypes.node,
  resetKey: PropTypes.string,
};

export default ErrorBoundary;
