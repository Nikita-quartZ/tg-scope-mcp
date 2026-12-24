import AppKit

// Draw the same paper plane as the owner panel at each macOS icon resolution.
let directory = URL(fileURLWithPath: CommandLine.arguments[1])
for size in [16, 32, 128, 256, 512] {
    for scale in [1, 2] {
        let pixels = size * scale
        let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: pixels, pixelsHigh: pixels,
                                      bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true,
                                      isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
        NSGraphicsContext.saveGraphicsState()
        let graphics = NSGraphicsContext(bitmapImageRep: bitmap)!
        NSGraphicsContext.current = graphics
        let unit = CGFloat(pixels) / 44
        graphics.cgContext.scaleBy(x: unit, y: unit)
        graphics.cgContext.translateBy(x: 4, y: 4)
        let tile = NSBezierPath(roundedRect: CGRect(x: 0, y: 0, width: 36, height: 36),
                                xRadius: 8.2, yRadius: 8.2)
        NSGradient(starting: NSColor(srgbRed: 0.06, green: 0.44, blue: 0.85, alpha: 1),
                   ending: NSColor(srgbRed: 0.24, green: 0.78, blue: 0.97, alpha: 1))!
            .draw(in: tile, angle: 80)
        let plane = NSBezierPath()
        plane.move(to: NSPoint(x: 6.7, y: 18.8))
        for (x, y) in [(28.7, 8.2), (23.7, 28.3), (14.9, 21.8), (24.5, 12.3), (12.3, 19.5)] {
            plane.line(to: NSPoint(x: x, y: 36 - y))
        }
        plane.close()
        NSColor.white.setFill()
        plane.fill()
        NSGraphicsContext.restoreGraphicsState()
        let name = "icon_\(size)x\(size)" + (scale == 1 ? "" : "@2x") + ".png"
        try bitmap.representation(using: .png, properties: [:])!.write(to: directory.appendingPathComponent(name))
    }
}
