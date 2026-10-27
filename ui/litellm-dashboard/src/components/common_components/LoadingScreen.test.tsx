import { render, screen } from "@testing-library/react";
import { describe, it, expect } from "vitest";
import LoadingScreen from "./LoadingScreen";

describe("LoadingScreen", () => {
  it("should render", () => {
    render(<LoadingScreen />);
    expect(screen.getByText("Loading...")).toBeInTheDocument();
  });
});

describe("LoadingScreen branding", () => {
  it("shows the CompTech logo", () => {
    render(<LoadingScreen />);
    expect(screen.getByAltText("Comptech AI Gateway")).toBeInTheDocument();
  });
});
