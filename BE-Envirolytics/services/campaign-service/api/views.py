# from django.shortcuts import render
# from rest_framework import generics, status
# from rest_framework.decorators import api_view, permission_classes
# from rest_framework.permissions import AllowAny, IsAuthenticated
# from rest_framework.response import Response
# from rest_framework_simplejwt.authentication import JWTAuthentication
# from rest_framework_simplejwt.exceptions import AuthenticationFailed, InvalidToken
# from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

# from .models import Activity, Campaign, Participant
# from .permissions import IsAdmin, IsLocalGovernment, IsOwner, IsOwnerOrAdmin
# from .serializers import ActivitySerializer, CampaignSerializer, ParticipantSerializer


# # Create your views here.


# class CampaignListView(generics.ListAPIView):
#     queryset = Campaign.objects.all()
#     serializer_class = CampaignSerializer
#     permission_classes = [IsLocalGovernment]


# class CampaignCreateView(generics.CreateAPIView):
#     queryset = Campaign.objects.all()
#     serializer_class = CampaignSerializer
#     permission_classes = [IsLocalGovernment]


# class CampaignRetrieveUpdateDestroyView(generics.RetrieveUpdateDestroyAPIView):
#     queryset = Campaign.objects.all()
#     serializer_class = CampaignSerializer
#     permission_classes = [IsOwner]


# class CampaignDetailView(generics.RetrieveAPIView):
#     queryset = Campaign.objects.all()
#     serializer_class = CampaignSerializer
#     permission_classes = [AllowAny]


# class CampaignActivityListView(generics.ListAPIView):
#     queryset = Activity.objects.all()
#     serializer_class = ActivitySerializer
#     permission_classes = [AllowAny]


# # class CampaignActivityCreateView(generics.CreateAPIView):
# #     queryset = Activity.objects.all()
# #     serializer_class = ActivitySerializer
# #     permission_classes = [IsOwner]

# class ActivityCreateView(generics.CreateAPIView):
#     queryset = Activity.objects.all()
#     serializer_class = ActivitySerializer
#     permission_classes = [IsOwner]

#     def get_serializer_context(self):
#         context = super().get_serializer_context()
#         context['campaign_id'] = self.kwargs.get('pk')
#         return context




# class CampaignActivityRetrieveUpdateDestroyView(generics.RetrieveUpdateDestroyAPIView):
#     queryset = Activity.objects.all()
#     serializer_class = ActivitySerializer
#     permission_classes = [IsOwner]


# class CampaignActivityDetailView(generics.RetrieveAPIView):
#     queryset = Activity.objects.all()
#     serializer_class = ActivitySerializer
#     permission_classes = [AllowAny]


# class ActivityParticipantListView(generics.ListAPIView):
#     queryset = Participant.objects.all()
#     serializer_class = ParticipantSerializer
#     permission_classes = [AllowAny]


# class ActivityParticipantCreateView(generics.CreateAPIView):
#     queryset = Participant.objects.all()
#     serializer_class = ParticipantSerializer
#     permission_classes = [AllowAny]


# class ActivityParticipantRetrieveUpdateDestroyView(
#     generics.RetrieveUpdateDestroyAPIView
# ):
#     queryset = Participant.objects.all()
#     serializer_class = ParticipantSerializer
#     permission_classes = [IsOwnerOrAdmin]


# class ActivityParticipantDetailView(generics.RetrieveAPIView):
#     queryset = Participant.objects.all()
#     serializer_class = ParticipantSerializer
#     permission_classes = [AllowAny]
