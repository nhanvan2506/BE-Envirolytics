from rest_framework.views import APIView

from ...permissions import IsAdmin
from ...security import enforce_csrf, should_enforce_csrf


class AdminProtectedAPIView(APIView):
    permission_classes = [IsAdmin]

    def initial(self, request, *args, **kwargs):
        if should_enforce_csrf(request):
            enforce_csrf(request)
        super().initial(request, *args, **kwargs)
