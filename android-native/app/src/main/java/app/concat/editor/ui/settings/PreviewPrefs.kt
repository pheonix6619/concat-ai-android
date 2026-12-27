// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 Jareer Abdullah

package app.concat.editor.ui.settings

import android.app.ActivityManager
import android.content.Context
import androidx.annotation.StringRes
import app.concat.editor.R
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow

/** Preview render resolution scale for smooth scrubbing on low-end devices. Exports stay full resolution. */
enum class PreviewQuality(val key: String, val scale: Float, @StringRes val label: Int) {
    Full("full", 1.0f, R.string.common_full),
    Half("half", 0.5f, R.string.previewPane_half),
    Quarter("quarter", 0.25f, R.string.previewPane_quarter),
}

/** Preview graphics backend supported directly by `concat-mobile/src/preview.rs`. */
enum class PreviewBackend(val mode: String, val title: String) {
    Vulkan("vulkan", "Vulkan"),
    OpenGl("gl", "OpenGL"),
    Cpu("cpu", "CPU"),
}

object PreviewPrefs {
    private const val PREFS = "concat_preview"
    private const val KEY_QUALITY = "quality"
    private const val KEY_BACKEND = "backend"
    private const val LOW_RAM_BYTES = 6L * 1024L * 1024L * 1024L

    private val _quality = MutableStateFlow(PreviewQuality.Full)
    val quality: StateFlow<PreviewQuality> = _quality

    private val _backend = MutableStateFlow(PreviewBackend.Vulkan)
    val backend: StateFlow<PreviewBackend> = _backend

    @Volatile private var loaded = false

    fun load(context: Context) {
        if (loaded) return
        loaded = true
        val prefs = context.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val savedQuality = prefs.getString(KEY_QUALITY, null)
        _quality.value = PreviewQuality.entries.firstOrNull { it.key == savedQuality }
            ?: defaultQuality(context)
        val savedBackend = prefs.getString(KEY_BACKEND, null)
        _backend.value = PreviewBackend.entries.firstOrNull { it.mode == savedBackend }
            ?: PreviewBackend.Vulkan
    }

    fun setQuality(context: Context, next: PreviewQuality) {
        loaded = true
        _quality.value = next
        context.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit().putString(KEY_QUALITY, next.key).apply()
    }

    fun setBackend(context: Context, next: PreviewBackend) {
        loaded = true
        _backend.value = next
        context.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit().putString(KEY_BACKEND, next.mode).apply()
    }

    private fun defaultQuality(context: Context): PreviewQuality {
        val manager = context.getSystemService(ActivityManager::class.java) ?: return PreviewQuality.Full
        val info = ActivityManager.MemoryInfo()
        manager.getMemoryInfo(info)
        return if (manager.isLowRamDevice || info.totalMem in 1 until LOW_RAM_BYTES) {
            PreviewQuality.Half
        } else {
            PreviewQuality.Full
        }
    }
}
