"""Food recognition facade delegating image analysis to GeminiClient."""

from backend.utils.gemini_client import GeminiClient


class FoodRecognizer:
    """Facade for food image recognition."""

    def __init__(self, client: GeminiClient | None = None):
        self.client = client or GeminiClient()

    def recognize_image_data(self, image_data: bytes, content_type: str) -> dict:
        """Analyze raw food image bytes using Gemini AI."""
        return self.client.analyze_food_image(image_data, content_type)
