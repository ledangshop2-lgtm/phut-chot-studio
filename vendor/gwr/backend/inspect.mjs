// Explains WHY a file was skipped: is it an untouched Gemini render at all?
// Usage: node inspect.mjs <image-path>   -> one line of JSON on stdout
import sharp from 'sharp';
import {
    matchOfficialGeminiImageSize,
    resolveOfficialGeminiWatermarkConfig,
    resolveGeminiWatermarkSearchConfigs
} from './node_modules/@pilio/gemini-watermark-remover/src/core/geminiSizeCatalog.js';

const file = process.argv[2];

try {
    const meta = await sharp(file).metadata();
    const { width, height, format, hasAlpha, density } = meta;
    const official = matchOfficialGeminiImageSize(width, height) ?? null;
    const config = resolveOfficialGeminiWatermarkConfig(width, height) ?? null;
    const expected = config
        ? {
              ...config,
              x: width - config.marginRight - config.logoSize,
              y: height - config.marginBottom - config.logoSize
          }
        : null;
    // Every (logoSize, margin) pair the engine will actually probe for this
    // size — the shift fallback needs a target from exactly this list.
    let searched = [];
    try {
        searched = (resolveGeminiWatermarkSearchConfigs(width, height) ?? []).map((c) => ({
            logoSize: c.logoSize,
            marginRight: c.marginRight,
            marginBottom: c.marginBottom,
            alphaVariant: c.alphaVariant ?? null,
            x: width - c.marginRight - c.logoSize,
            y: height - c.marginBottom - c.logoSize
        }));
    } catch {
        searched = [];
    }
    process.stdout.write(
        JSON.stringify({
            ok: true, width, height, format, hasAlpha, density, official, expected, searched
        })
    );
} catch (error) {
    process.stdout.write(JSON.stringify({ ok: false, error: String(error?.message ?? error) }));
}
