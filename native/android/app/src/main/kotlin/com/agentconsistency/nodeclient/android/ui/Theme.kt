package com.agentconsistency.nodeclient.android.ui

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

val AppBackground = Color(0xFFF6F7FB)
val AppSurface = Color(0xFFFFFFFF)
val AppPrimary = Color(0xFF1F5FBF)
val AppOnSurfaceVariant = Color(0xFF5B6472)
val AppOutline = Color(0xFFD8DDE6)

private val LightColors = lightColorScheme(
    primary = AppPrimary,
    onPrimary = Color.White,
    primaryContainer = Color(0xFFDDE8FF),
    onPrimaryContainer = Color(0xFF0B2A5B),
    secondary = Color(0xFF4A5D7A),
    onSecondary = Color.White,
    background = AppBackground,
    onBackground = Color(0xFF151C28),
    surface = AppSurface,
    onSurface = Color(0xFF151C28),
    surfaceVariant = Color(0xFFEEF1F7),
    onSurfaceVariant = AppOnSurfaceVariant,
    outline = AppOutline,
    error = Color(0xFFB3261E),
    onError = Color.White,
)

/** Light Material 3 theme for the native Android client. */
@Composable
fun NodeClientTheme(content: @Composable () -> Unit) {
    MaterialTheme(colorScheme = LightColors, content = content)
}
