from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication

class MicroserviceJWTAuthentication(JWTAuthentication):
    """
    Custom JWT authentication for microservices.
    Does not require User model lookup - extracts user info from JWT claims.
    """
    
    def authenticate(self, request):
        try:
            # Get raw token from header
            raw_token = self.get_raw_token(self.get_header(request))
            if raw_token is None:
                return None
            
            # Validate the JWT token
            validated_token = self.get_validated_token(raw_token)
            
            # Create a user object from token claims
            user = type('User', (), {
                'id': validated_token.get('user_id'),
                'username': validated_token.get('username', ''),
                'role': validated_token.get('role', ''),
                'is_authenticated': True
            })()
            
            return (user, validated_token)
        
        except Exception as e:
            raise AuthenticationFailed(str(e))
