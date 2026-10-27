import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import NotFound from "./not-found";

describe("NotFound (Comptech)", () => {
  it("shows the Comptech logo and a way home", () => {
    render(<NotFound />);
    expect(screen.getByAltText("Comptech AI Gateway")).toBeTruthy();
    expect(screen.getByText("Page not found")).toBeTruthy();
  });
});
