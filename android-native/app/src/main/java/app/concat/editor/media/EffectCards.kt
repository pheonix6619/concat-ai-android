// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 Jareer Abdullah

package app.concat.editor.media

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.util.LruCache
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.produceState
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import app.concat.editor.ui.components.ConcatIcon
import app.concat.editor.ui.icons.ConcatIcons
import app.concat.editor.ui.theme.ConcatColors
import java.io.IOException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/**
 * In-memory cache of pre-rendered effect, filter and transition thumbnails
 * bundled under `assets/effect-cards/<packageId>.jpg`.
 *
 * Cards are decoded downsampled to RGB_565 (~65 KB each at 180×180), so all
 * 133 built-in visual cards fit comfortably inside the cache while scrolling.
 */
object EffectCardCache {
    private const val ASSET_DIR = "effect-cards"
    private const val CACHE_BYTES = 10 * 1024 * 1024

    private val lock = Any()
    private val bitmaps = object : LruCache<String, ImageBitmap>(CACHE_BYTES) {
        override fun sizeOf(key: String, value: ImageBitmap): Int = value.width * value.height * 2
    }
    private val missing = HashSet<String>()

    fun peek(packageId: String): ImageBitmap? = synchronized(lock) { bitmaps.get(packageId) }

    fun trim(fraction: Double) {
        synchronized(lock) {
            if (fraction <= 0.0) {
                bitmaps.evictAll()
            } else {
                bitmaps.trimToSize((CACHE_BYTES * fraction).toInt())
            }
        }
    }

    suspend fun load(context: Context, packageId: String): ImageBitmap? {
        synchronized(lock) {
            bitmaps.get(packageId)?.let { return it }
            if (packageId in missing) return null
        }
        return withContext(Dispatchers.IO) {
            try {
                val options = BitmapFactory.Options().apply {
                    inSampleSize = 2
                    inPreferredConfig = Bitmap.Config.RGB_565
                }
                val decoded = context.applicationContext.assets
                    .open("$ASSET_DIR/$packageId.jpg")
                    .use { stream -> BitmapFactory.decodeStream(stream, null, options) }
                    ?.asImageBitmap()
                synchronized(lock) {
                    if (decoded != null) {
                        bitmaps.put(packageId, decoded)
                    } else {
                        missing += packageId
                    }
                }
                decoded
            } catch (error: CancellationException) {
                throw error
            } catch (_: IOException) {
                synchronized(lock) { missing += packageId }
                null
            }
        }
    }
}

@Composable
fun rememberEffectCard(packageId: String, kind: String): ImageBitmap? {
    val context = LocalContext.current
    val shouldLoad = kind != "audio"
    val bitmap by produceState(
        initialValue = if (shouldLoad) EffectCardCache.peek(packageId) else null,
        key1 = packageId,
        key2 = kind,
    ) {
        if (shouldLoad && value == null) {
            value = EffectCardCache.load(context, packageId)
        }
    }
    return bitmap
}

/**
 * Renders the bundled preview card for an effect, filter or transition, or a
 * clean kind-specific icon tile for audio effects and unbundled packages.
 */
@Composable
fun PackageCardArtwork(
    packageId: String,
    kind: String,
    modifier: Modifier = Modifier,
    alpha: Float = 1f,
    iconSize: Dp = 24.dp,
) {
    val card = rememberEffectCard(packageId, kind)
    if (card != null) {
        Image(
            bitmap = card,
            contentDescription = null,
            contentScale = ContentScale.Crop,
            alpha = alpha,
            modifier = modifier.fillMaxSize(),
        )
    } else {
        val icon = when (kind) {
            "audio" -> ConcatIcons.Waveform
            "filter" -> ConcatIcons.Filter
            "transition" -> ConcatIcons.Film
            else -> ConcatIcons.Sparkle
        }
        Box(
            modifier = modifier.fillMaxSize().background(ConcatColors.raised),
            contentAlignment = Alignment.Center,
        ) {
            ConcatIcon(icon, tint = ConcatColors.fgMuted.copy(alpha = alpha), size = iconSize)
        }
    }
}
