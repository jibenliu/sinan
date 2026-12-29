# Release minification is disabled for this first client increment
# (isMinifyEnabled = false), so no keep rules are required yet.
#
# If minification is enabled later, keep kotlinx.serialization generated
# serializers for the core DTOs, for example:
# -keep class com.agentconsistency.nodeclient.core.models.** { *; }
# -keep class com.agentconsistency.nodeclient.core.api.ApiErrorPayload { *; }
# -keepattributes *Annotation*, InnerClasses
# -dontnote kotlinx.serialization.**
